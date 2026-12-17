# Integrations Workspace Standard

> Status: Locked canonical baseline under **KAORI Integrations Lock v1** (`docs/design/KAORI_INTEGRATIONS_LOCK_V1.md`).

Latest locked refinement: **KAORI Integrations Lock v1.1**.

## Purpose

This standard aligns the Integrations Overview, provider registries, source bindings, runtime evidence, and Kubernetes connection workspace without flattening provider-specific operational detail.

## Global Hierarchy

```text
Hero
Controls / Filters
Bright Operational Evidence
Provider-Specific Technical Evidence
Darker Interpretation or Recommended Action
Pagination / Lifecycle Actions
```

**Post-Hero content rule (#2672):** page-level workspaces should transition
directly from the Hero to the relevant operational content, not insert an
additional generic view heading and descriptive paragraph immediately below
the Hero. A purpose-specific section heading and short description **above
its associated content card/table** is permitted and preferred when it
identifies a distinct operator task or evidence set (for example, Delivery
Journal or Configured Channels). Reuse the shared `section_intro` macro;
do not invent a page-local title treatment. On Integrated Workspace Tabs,
display numeric badges only when they are materially actionable and not
already represented by canonical table result counts; Notification Channels
tabs intentionally have no count badges.

**Vault Full Validation parity (Human UAT #4836):** the Vault
`Validation & Capabilities` tab must use the same shared
`connection_validation_header` (with loading), `_validation_poller`,
`_provider_job_status`, `_capability_readiness`, and
`_readiness_explanation` contracts as Harbor and Metrics Source.
`Run Full Validation` POSTs via HTMX to the **validation workspace
child**, replacing only that child and polling the canonical
`JobExecution` task until terminal; JavaScript-disabled POST retains
PRG fallback. Polling checks the integration type and canonical instance
identity, while terminal feedback is user/subscriber scoped and
no-store; the shared tab badge and provider posture update via OOB.
Never render a full raw task UUID or one-off status paragraph above
the decision panel. Pending jobs show shared, concise job status and
disable duplicate mutation actions; async job success never substitutes
for committed Vault readiness evidence.

The Vault Capability Registry contains **four** API contracts from
the existing Vault adapter: `health`, `approle`, and `token_lookup`
are Required; `mount_metadata` is Optional. Three committed required
APIs can be observed even when an older Vault release is
`degraded` for compatibility: display honest 3/3 required coverage
and a separate compatibility warning, not an empty/not-ready API
score. The optional `sys/mounts` discovery may be unavailable
because of AppRole permissions; it must not appear as a giant
`Permission Unavailable` KPI or block core validation. Reuse the
shared capability table geometry and semantic statuses for API
contracts and evidence, with the independent KV v2/PKI Inventory
and Runtime Freshness responsibilities unchanged. When a current
validation is blocked or not observed, do not display stale prior
capability records as newly Ready.

**Vault permission guidance and capability explorer (Human UAT #4849):**
Vault Configuration retains the shared provider Connection Contract and places the
bounded **Minimum Vault Permission & Policy Example** in its shared setup-reference
slot after Operational Context and before the Configure Connection footer (#5455).
The summary, native dialog, integrated tabs and technical verification panels reuse
existing components. Baseline Validation, Mount Discovery and KV v2 Metadata are
separate tabs with independent copy actions; no provider-managed policy writes. It shows one AppRole Full Validation baseline requiring only
`auth/token/lookup-self` read; `sys/health` and AppRole login do not imply
elevated client token ACL. Optional `sys/mounts` read and approved, named
KV v2 `metadata` LIST/read examples are independent, never automatically
granted or combined with KV `data/*` access. A Vault administrator must
review and assign all policies; KAORI may never expose tokens, SecretID,
Secret payloads or PKI mutation through this guide.

Vault Validation's Capability Registry reuses the Kubernetes capability
explorer's shared tables, filter controls, canonical five-row default and
5/10/25/50 choices, and native View More dialog. A separate, read-only,
`integrations.manage`-protected fragment filters the same **four** committed
provider API contracts without invoking Vault during rendering. Search,
requirement and status filters reset the page, preserve Rows and distinguish
Ready, optional Limited, Required Gap and Not Observed. The short readiness
helper should occupy one desktop line where space permits, wrap naturally
on narrow screens, and never truncate. At four contracts, one pagination
page is expected by default; do not fabricate more rows to match Kubernetes.
Provider release compatibility stays distinct from required API coverage.

**Vault Capability View More evidence hierarchy (Human UAT #4860):**
The Vault `Validation & Capabilities → Capability Registry → View More`
uses the same native detail dialog and shared capability detail hierarchy
as Kubernetes (#5387): Capability Contract with semantic status and decision
text, four-fact snapshot, grouped Validation Evidence rows, Operational
Decision rows, Verification Command and Evidence Boundary. Reuse the
existing Violet modal, icons, status, labels and responsive layout.
Vault-specific evidence is strictly limited to the approved adapter
contract and latest qualifying persisted Full Validation snapshot:
the three displayed dimensions (API contract, identity/access, committed
observation) are **not three separately persisted Vault checks**.
Required API capability Ready can coexist with Degraded release
compatibility; optional sys/mounts permission failure stays Limited,
and missing current validation stays Not Observed. Runtime Health and
KV v2/PKI inventory remain independent owners.

**Vault Inventory & Lifecycle parity (Human UAT #4884):**
Vault uses the same full-width MinIO/Kubernetes hierarchy for its
fourth connection-detail domain: Inventory & Lifecycle header and Guide,
horizontal **Inventory & Lifecycle Decision**, four decision facts,
authority/retention boundaries, Next Lifecycle Action, **KAORI Operational
Consumers**, and a compact full-width **Committed Evidence Sources**
registry followed by Evidence Ownership. Use existing Violet shared
table/status/record-action/native modal primitives.

Vault has **three separately committed evidence streams**, not three
guaranteed ready/active bindings: KV v2 metadata, public PKI issuers,
and optional stored PKI certificates. The tab badge reflects the count
of streams that actually have committed timestamps (or `Not Collected`),
not a static `Committed Evidence` label or provider Full Validation.
Each stream retains its own approved mount count, committed coverage,
observed count, collection state, and latest committed timestamp.
Missing observed data must say `Not Collected`, never a fabricated
zero. Aggregated evidence stream count is informational, **not**
a source readiness score or consumer-grant claim. Metadata-only
View More is available via the existing Integration native dialog,
and any Jobs handoff retains `jobs.view` authorization.

**Vault guarded Delete Connection (Human UAT #4900):**
Vault now follows the approved MinIO **Delete Connection** placement,
critical button, shared confirmation dialog and CSRF-protected POST.
Unlike MinIO, it is **not an asset owner**: only the KAORI Vault provider
registration and encrypted AppRole SecretID are removed, never provider
Vault objects or retained runtime/JobExecution/Activity Audit evidence.
Use `provider_deletion_guard` under the existing resource admission
lock, and additionally deny removal if canonical IntegrationBindings,
KV v2 Secret representations/collection states, public PKI issuers/
collection states or stored PKI certificates/collection states exist.
Those committed evidence references are protected by RESTRICT foreign
keys and must **never** be cascaded or silently deleted. If blocked,
show the blocking condition count and a disabled Delete Connection
button; the POST guard must run again and fail safely even if a stale
client submits. Eligible clean registrations use the shared native
confirmation and operational Activity Audit/toast; SQL errors roll back
and are reported without leaking Vault credentials or provider details.
The Lifecycle Gate can show Ready/Guardrails Passed only after the
committed dependency guard has actually completed; otherwise it is
Blocked. Do not invent MinIO's asset-scoped Observability bindings,
reusable source destruction, or provider-side Secret/PKI revocation.
KAORI operational consumers remain bounded, independently owned
read-only evidence. No live Vault request occurs during rendering or
deletion.

**Vault Evidence Ownership text density (Human UAT #4900):**
Use a concise provider-aware single desktop line: `KAORI commits scoped
metadata; Vault owns Secrets and PKI; observability stays separate.`
Keep natural mobile wrapping and the shared Evidence Ownership band.

**Vault Runtime Refresh in-place worker lifecycle (Human UAT #4889):**
Vault Runtime & History now follows the already-approved Kubernetes/MinIO
POST → HTMX workspace replacement → scoped job-status poll → terminal
replacement pattern. The Refresh Runtime / Refresh Running button labels,
loading bar, disabled submit, job indicator and poller are **reused from
shared KAORI components**. The POST preserves CSRF/RBAC and the normal
non-HTMX redirect fallback, while an HTMX POST replaces only
`#vault-runtime-content`, never the whole detail page. That region
contains Runtime Decision, committed Runtime Evidence and canonical Recent
Runtime Observations together, with a single unique DOM ID and existing
framed-tab badge OOB update.

Only a snapshot with `secrets_pki` integration type, the selected canonical
connection ID and `runtime_refresh` operation is authorized for
`GET /instances/<id>/runtime/status/<task_id>`. Standard no-cache polling
returns the latest independently committed observation, history, safe
feedback/toast and tab badge. The poller disappears at terminal status;
the standard notification refresh trigger applies. A conflicting Full
Validation task must not be impersonated as Runtime Refresh. A missing
or inaccessible task fails closed; no new live provider call, custom
polling JavaScript, rendered token, or bypass of the job lock is permitted.

**Vault Runtime badge and action density (Human UAT #4879):**
The framed `Runtime & History` badge shows the **committed runtime
observation health label** supplied by `runtime_observation_state_view`,
exactly as Kubernetes does, rather than a generic `Jobs & Evidence`
activity label. Show Healthy, Degraded, Unhealthy, or Not Observed
according to the latest persisted observation. Never derive that tab badge
from Full Validation readiness, mere connection status, or a live Vault
request. Only non-HTMX POST Runtime Refresh redirects to the detail page;
HTMX refresh updates runtime and tab badge in place after the worker completes.

For the horizontal Runtime Decision, all five state-specific
`Next Operational Action` strings should be concise and fit naturally
on one desktop line in the existing two-column card. The Degraded
instruction is `Review Vault health, remediate, then refresh runtime.`
Keep runtime vs validation semantics and natural mobile wrapping;
do not introduce global truncation or duplicate a remediation panel.

**Vault Runtime & History parity (Human UAT #4872):**
Vault reuses the horizontal `integrations/components/_runtime_decision.html`
for the current Runtime Decision, with committed score/posture, runtime
gate, historical validation readiness and observation context; never
render a raw runtime task UUID. Use the existing provider job-status
indicator when a refresh worker job is active, without introducing an
independent queue state or falsely claiming completion.

Immediately below the decision, Vault follows the Kubernetes full-width
`Runtime Evidence` presentation: one persisted Provider Contract band
with detected version, observed capability/compatibility profiles and
observed count; compact diagnostic rows derived only from persisted
`IntegrationRuntimeObservation`; and an explicit Evidence Boundary.
Missing observations must show Not Observed, not live provider health
or stale Full Validation identity. Do not fabricate Kubernetes lifecycle
bands or per-check evidence for Vault.

The separate local four-column `Committed Runtime History` table is
retired. Vault must include the existing
`integrations/partials/_runtime_history.html`, with common
`runtime_history_view` projection and existing repository pagination.
The authorized `vault.runtime_history` GET endpoint returns only the
selected Vault connection's immutable observations to the canonical
HTMX/normal-GET registry. It supports trigger/health/readiness filters,
page-size 5/10/25/50, posture strip, six columns, shared View More
evidence modal, loading/empty states and numeric pagination.
Runtime observation browsing never causes a live Vault API request;
Full Validation, provider runtime and Secrets/PKI inventory retain
independent evidence ownership. The temporary UAT holding branch
still needs executable QA and Human Acceptance before official admission.

**Vault View More copy-density refinement (Human UAT #4864):**
Across all four Vault capability View More dialogs, the Capability Decision
summary, Verification Command helper and Identity Boundary value should
fit one desktop line where space permits. The API Contract, Identity & Access
and Committed Observation descriptions use the shared grouped rows (#5387).
Use concise provider-aware English; keep the complete evidence text visible
with natural wrapping rather than clipping or forcing a line budget. Distinct
Ready, Limited, Required Gap and Not Observed messages remain accurate,
and the short modal summary must not replace the separately governed
runtime, compatibility, inventory or credential boundaries. Apply changes
in the existing shared Vault capability-detail partial so each View More
record inherits the same hierarchy; do not apply a blanket global
truncate rule to unrelated provider dialogs.

The Verification Command is **operator-side guidance**, never a live
provider call during page rendering. A Copy Script is available only
for read-only Vault CLI probes run under an already approved operator
context with sensitive response output suppressed; their result cannot
be presented as the managed KAORI AppRole Full Validation. For AppRole
login, deliberately show the non-executable guidance state instead
of generating or copying any RoleID, SecretID or token-bearing script.
No policy grant, credential reveal, PKI mutation or provider adapter
extension is permitted by modal parity.

**Vault provider detail post-Hero review (Human UAT #4835):** after the
Vault connection Hero, render the shared **four-tab framed connection
workspace** directly, matching other provider detail pages. The formerly
injected `Operational Evidence` four-link panel to capability-wide
Overview / Inventory / Lifecycle / Certificate Analytics was rejected by
Human Visual UAT as a nonstandard page-local middle tier. Those
independent Secrets & PKI capability workspaces retain their canonical
navigation and authorization; Vault provider configuration access must
not grant `secrets_pki.view` or `analytics.view`. This Human UAT decision
supersedes the panel presentation requested by older open navigation
issue #2775; it does not supersede its security boundary. The shared
Configuration `Approved KV v2 Mounts` evidence helper remains concise
(`Requires approved scope and read-only metadata access.`) and wraps
naturally without forced two-line CSS.

Primary source, runtime, validation, capability, binding, and coverage evidence uses `bg-surface-card`. `bg-surface-hover` is reserved for interpretation, warning context, remediation, attention strips, and destructive-boundary guidance.

## Shared Components

Canonical Integrations presentation lives under:

```text
app/templates/integrations/components/_workspace.html
app/templates/integrations/components/_provider_registry.html
app/templates/integrations/components/_semantic_status.html
```

Responsibilities:

- `_workspace.html` owns section shells, headers, bright metric strips, controls, and interpretation panels.
- `_provider_registry.html` owns provider-registry headers, filters, loading, and full-page/HTMX pagination ownership.
- `_semantic_status.html` is the Integrations adapter to global `components/table_label.html`; it must not define an independent palette.

Provider templates supply factual labels, icons, endpoint data, compatibility evidence, and actions. They do not copy shared geometry or semantic colors.

The seven provider landing Overviews reuse the Inventory metadata-label
grammar: a visible `metrics|length` **Indicators** count beside the title,
**without any extra icon-only Info Tip or Guide** (2026-11-14 Human Visual UAT).
Provider authority and evidence boundaries are explained by existing Coverage,
Registry and detail-level Guides, not an adjacent Overview tooltip. The shared
Overview macro retains legacy provider-context parameters for call-site
compatibility; those parameters are not rendered as another title control.
The six provider registries rendered by `_provider_registry.html::registry_header`
use a single title-adjacent Guide. Vault's existing `table_ui.inventory_block_header(title_extra=...)`
owns the seventh registry Guide. Never restore the Guide in the nested
Integration Workspace header (#4544); the Registry Guide is the correct
location for explanation of connection listing and evidence boundaries.
Use short natural desktop descriptions instead of `whitespace-nowrap`
or truncated content.

**Registration helper copy (#4698):** Keep the Endpoint & Access,
Registration Flow, Related Operational Workspace, and enable-gate helper
sentences concise (target at most 80 characters each), naturally wrapping on
mobile. Registration creates connection identity; successful Full Validation
separately governs consumer eligibility, and consumer bindings retain their
own authority. Disabled connections remain stored but unavailable to
consumers. Do not introduce line clamps, ellipsis, `whitespace-nowrap`,
smaller typography, or a second registration component to fit the copy.
Shortening guidance must not change connection-test proof invalidation,
TLS/authentication, submission, or initial-cluster binding behavior.

All seven Integration provider connection-detail workspaces place the canonical
title-adjacent Violet `components/info_tip.html::render(..., variant='guide')`
beside their **four primary tab section titles**: Connection Contract,
Full Validation, Runtime Health & Diagnostics, and the provider-owned
Inventory & Lifecycle or Bindings & Consumers. Kubernetes also guides the
separately governed Capsule Cluster RBAC Bootstrap header. The shared
`_provider_configuration_contract.html` owns the six-provider Configuration
Guide (including immutable Ansible source connections); validation/runtime call the existing
`connection_validation_header.html::render(title_extra=...)`; hand-owned
headers retain the same adjacent title layout. Do not duplicate the
provider Overview Guide in the inner Integration Workspace header (#4544),
change evidence ownership, or hide operational status/actions in a Guide.

## Domain Landing Workspace Contract

`Orchestration`, `Observability`, `Storage`, and `Registry` use one shared domain landing pattern. Domain pages do not invent provider-specific cards or a Storage-only composition.

```text
Hero / Domain Posture
Capability Registry
Domain Workspace
├── Provider Registry
└── Bindings
Domain Operating Boundary
```

The **Provider Registry** lists canonical `IntegrationInstance` targets owned by the domain. It uses the global five-row default and `5 / 10 / 25 / 50` page sizes, provider readiness, capability ownership, consumer-binding count, and one route back to the product-specific workspace. Provider workspace actions remain visible in the workspace header in both empty and populated states; registration/navigation actions MUST NOT exist only inside an empty-state row.

The **Bindings** tab is a consumer registry, not a duplicate of provider ownership. Native asset-owner attachments such as Kubernetes→`kubernetes_cluster` and MinIO→`object_storage_system` remain internal ownership evidence and are not displayed or counted as consumer bindings. The tab includes:

- Metrics Source, Alertmanager, or future reusable-source bindings whose `asset_type` is owned by the current domain; and
- bindings whose source provider belongs to a source-oriented domain such as Observability.

This means Orchestration shows Metrics Source/Alertmanager consumer bindings targeting Kubernetes clusters while Kubernetes API ownership remains in Provider Registry. Storage behaves the same way: MinIO owns the `object_storage_system`, while Metrics Source and Alertmanager appear only after explicit consumer binding. Observability shows Metrics Source/Alertmanager bindings across their consumer assets because those providers own the source side.

The **Provider Registry / Consumer Bindings** switch is server-owned and uses HTMX replacement of `#domain-workspace` with URL push-state. HTMX requests targeting that workspace return the workspace partial itself; they must not render the entire domain page and then rely on `hx-select` to discard unused Hero/Capability markup. Only the selected registry is materialized for the request.

Both domain registries follow the canonical KAORI table interaction contract: Search plus relevant status/provider filters, five-row default with `5 / 10 / 25 / 50`, `Clear Filters` only when filters are active, filter changes reset the active page to 1, and Rows is preserved. Provider Registry and Consumer Bindings keep independent filter/page-size state while switching tabs. Filtered zero uses `No Results`; first-use zero uses the canonical setup/no-data state.

Domain posture and counts are consumer-correct. Native owner attachments are excluded from the `Bindings` badge, Hero binding metric, Capability Registry binding count, and Consumer Bindings table. A registered provider target that is disabled or inactive is `Attention`, not `Not Configured`; `Not Configured` is reserved for a domain/provider with no registered target.

Performance ownership is bounded: Provider Registry reads only lightweight binding fields needed for counts, the Consumer Bindings tab loads binding validation/detail evidence only when selected, and provider-specific detail URLs are resolved only after pagination for the visible page. Domain landing services must not preload `IntegrationInstance.bindings` or resolve provider-specific records for every off-page target.

Managed asset ownership is declared by Integration taxonomy capability metadata (`asset_types`). Domain landing services remain provider-neutral and must not query `KubernetesConnection`, `MetricsSource`, `AlertmanagerInstance`, `MinioInstance`, or future provider-specific models directly.


The Consumer Asset cell has **one shared visual identity** across domain
Consumer Bindings and the provider-owned Metrics Source / Alertmanager Consumer
Binding registries: `integrations/components/_workspace.html::consumer_asset_identity`.
It reuses the approved Violet `palette_icon` with the canonical managed-asset
title, then displays the stable asset key (domain registry) or consumer profile
(provider binding registry) as secondary context. An asset type identical to the
title is omitted **only from the second line** (case/whitespace-insensitive).
For **domain key-based rows**, custom names follow the same compact two-line
identity hierarchy as Orchestration: the asset name and the full correlation
key, without a distinct taxonomy label prepended to the key. The distinct type
remains available in the title tooltip and screen-reader context. For
**provider-owned profile-based rows**, a distinct type remains visible alongside
the profile; this preserves provider-specific consumer context without altering
binding identity. Type-specific icons follow the existing Integrations icon
vocabulary for Kubernetes, Object Storage, Vault, and default managed assets.
For numeric key-based rows, including Registry instances and Secrets & PKI
Vault instances, the shared cell renders the canonical asset key with the
compact `Asset ID:` label (for example `Asset ID: 6`). This is a display
convention, not an identifier conversion: Registry and Vault currently bind
to the string representation of the canonical `IntegrationInstance.id` integer.
Kubernetes and Object Storage use the UUID keys of their separate managed
asset models. The persisted `asset_type` + `asset_key` identity remains
unchanged; UUID and other nonnumeric domain keys retain their existing
key-only secondary line, without a duplicated taxonomy type prefix.
Long keys wrap naturally and remain available in full; do not use a duplicated
type prefix, truncated UUID, a page-local second icon system, or additional
provider lookups to decorate a binding. Repeated instances of one consumer
remain separate binding rows when they represent different bindings. This
presentation rule applies to all domain landing pages through their existing
shared workspace template and to the two provider-owned source binding
registries; it does not change source authority, validation, filters,
pagination, row navigation or binding identity.

Provider Core Validation and Binding Validation remain separate evidence boundaries on the domain page. Provider Registry readiness reflects provider Core Validation; the Bindings tab shows the selected consumer profile, selector, and binding validation status.


## Integration Overview Landing Contract

The global Integration Overview uses three server-owned deep workspaces:

```text
Provider Catalog
Runtime Overview
Domain Coverage
```

Only the selected deep workspace is built for a request. The page may always load the lightweight persisted provider portfolio needed by the Hero and Portfolio Snapshot, but it must not eagerly build Runtime observations, Domain Coverage presentation, or client-hidden deep panels that the operator did not open. Runtime Overview may read persisted runtime evidence; it must not imply that opening or refreshing the overview performs a live provider validation.

Operational semantics are explicit:

- `Ready for Use` requires a configured, enabled target with persisted readiness `ready`; a disabled target is never counted as ready for use.
- Overview portfolio aggregation uses canonical `IntegrationInstance` rows for registered integration types unless that type has an explicit specialized overview projection. The specialized set is limited to Kubernetes / Container Orchestrator, Metrics Source, and Alert Source; Object Storage, Registry, and future generic providers must not be excluded from canonical aggregation merely because they have provider-specific runtime adapters.
- an available Integration domain with zero registered targets is `Not Configured`, never `Ready`; workspace availability and target readiness are separate concepts.
- the Domain Coverage workspace labels implemented domains as `Available Domains`; `Operational Readiness` is derived from their actual targets.
- Runtime Overview uses the canonical shared Empty State contract: no targets is `Setup Required`, filtered zero is `No Results`.
- persisted runtime observations are provider-neutral evidence governed by the shared `runtime_observation` Data Lifecycle policy. Integration Overview may link to that policy, but retention execution remains owned by Platform Operations → Data Lifecycle.

Top-level workspace switching uses `framed_workspace_tabs.render_navigation(...)` with URL/HTMX ownership. Client-hidden copies of all three deep workspaces are prohibited.

Human UAT #6356: the Portfolio Snapshot leads into an icon-free shared
`section_intro` titled **Integration Workspace**, with concise supporting copy
outside the framed-tab HTMX replacement boundary. #6368 keeps the Overview
read-first and relocates **Origin Approvals** to **Settings → Integration Security**.
The canonical navigation entry requires both `integrations.manage` and
`system.manage`, matching the existing GET/POST authorization. The exact-origin
decision URL, network admission, audit and provider-specific qualification remain unchanged.

Integration Overview reads committed, canonical state with **SQL-first
portfolio aggregation** across registered provider types and a scoped Runtime
candidate/observation projection. The initial Catalog or Domain Coverage
request must not hydrate all Kubernetes, Metrics Source, Alertmanager, MinIO,
or Harbor ORM connections/bindings to calculate summary metrics. Canonical
`IntegrationInstance.enabled` and `lifecycle_status == active` gate Ready
counts for every provider, while keeping registered inactive identities
visible in the non-ready/disabled cohort.

Runtime Overview resolves provider records using the Integration Registry's
registered `record_model`, projects filtered and global counts in SQL, and
selects a stable five-row page (approved sizes 5/10/25/50) **before**
hydrating the selected provider objects and their latest persisted
`IntegrationRuntimeObservation`. Runtime observation identity remains the
provider **record** ID; View More detail URLs for extension providers use the
distinct canonical **integration** ID, converted through the provider module
rather than assuming independent sequences match. The provider-owned runtime
builder must not make live provider requests on GET. Full-page and HTMX
pagination preserve the canonical `integration_type` parameter.

DevContainer PostgreSQL query-count/fleet profiling, filter/page-size UAT
and actual provider detail modal verification remain admission evidence,
not substitutes for this committed-state architecture contract.

## Harbor Connection Configuration UAT Contract

Harbor's Connection Contract follows the shared provider configuration evidence
geometry: compact HTTPS/TLS trust copy in the four-column evidence card, and
permission examples from the existing modal without a broad-administration
recommendation. Desktop copy should fit its allocated context naturally
(approximately two TLS lines and one modal-note line); mobile must wrap safely
without truncation or `whitespace-nowrap`.

Harbor **Webhook Reconciliation** remains a provider-owned Configuration
section, not a Registry Governance action or delivery dashboard. Its compact
Violet hierarchy uses one header with the persisted semantic admission status,
two adjacent desktop panels (admission/last event and receiver/authentication)
inside a single compact divided surface, and a separate credential action row.
The receiver URL is shown in full, accepted authentication header examples use
compact inline code labels rather than a long helper paragraph, and a short
warning appears only when the request host is loopback. Mobile stacks naturally. Admission `Ready` means
credential admission is configured; it does **not** claim a received event,
successful delivery, executed Inventory refresh, or authoritative inventory
correctness. Scheduled reconciliation remains the recovery/correctness path.

Keep the existing CSRF-protected Generate/Rotate/Disable routes, `hx-target`
contract, redacted persisted digest, one-time display and Harbor-side
authentication headers intact. The generated token uses the shared warning
surface in a full-width responsive two-column confirmation: explanatory
text on the left and the one-time token field on the right at desktop widths,
stacked on mobile. Do not reintroduce a `max-w-3xl` inner card that strands
blank space. Do not log or preserve a live token in screenshots, issue text,
tests, or admission artifacts. This is presentation
only: no new webhook state, provider mutation, or delivery evidence.

## Provider Front Page Contract

Kubernetes, Metrics Source, Alertmanager, MinIO, Harbor, GitHub, and Vault provider landing pages use one canonical front-page hierarchy. Provider-specific technical evidence may differ inside the workspace, but the navigation and visual grammar must not.

```text
Operational Integration Hero
├── Registered Connections
├── Ready Connections
├── Consumer Bindings
└── Register Connection

<Provider> Integration Overview
├── N Indicators (shared Inventory-style metadata label; no extra Info Tip)
├── Registered Connections
├── Validated Connections
├── Needs Attention
└── Coverage Gaps

Provider Workspace
├── Integration Coverage
└── Connection Registry
```

Shared ownership is deliberate rather than visual copy/paste:

```text
app/templates/integrations/components/_provider_frontpage.html
  ├── provider Hero
  └── Integration Overview

app/templates/components/integration_workspace_tabs.html
  ├── Integration Coverage / Connection Registry semantics and panels
  └── delegates Tab Style 2 geometry to components/framed_workspace_tabs.html

app/templates/integrations/components/_provider_registry.html
  ├── canonical Connection Registry geometry and title-adjacent Guide
  ├── direct-provider Asset Coverage geometry
  └── observability Scope Coverage geometry
```

Provider pages supply provider-specific copy, routes, evidence, and row data. They must not duplicate the shared Hero, overview metrics, registry headers, `colgroup`, or table-width contract.

Canonical Connection Registry columns for Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor are:

```text
Connection | Endpoint / Scope | Core Readiness | Compatibility | Bindings | Actions
```

Alertmanager Connection Registry rows use the same six-column geometry,
but provider-specific factual evidence: **Connection** shows the complete
Alertmanager identity and description without truncation; **Endpoint / Scope**
shows the full URL and Alertmanager API v2 context; **Core Readiness** and
**Compatibility** show independent provider-backed semantic states on one
top-aligned baseline. Compatibility retains complete profile and detected
version with compact secondary spacing. The narrow **Bindings** column uses
the canonical `table_label.metadata_label(count_text(row.binding_count,
'Binding'))` (for example, `3 Bindings`) instead of an isolated number and a
clipped scope list. Bound scope type names are retained in the cell's native
title and assistive-only text, with detailed associations inspected using
**Manage**. Preserve the existing colgroup, action route, filter/pagination
and full-card HTMX replacement; do not add a second summary line that
truncates governed scope evidence or modify provider source data.

Kubernetes Connection Registry rows follow the header semantics without
changing shared six-column geometry: **Connection** shows cluster identity with
environment as secondary context; **Endpoint / Scope** shows the full Kubernetes
API URL with a secondary `Kubernetes API` descriptor; **Core Readiness** uses
the canonical semantic status indicator and shows the complete validation
timestamp without a redundant visible `Validated` prefix (its full meaning
remains available to assistive technology); **Compatibility** retains profile
and detected version on aligned lines. The existing `N Sources` metadata
label and its native association tooltip remain in **Bindings** (#4560), and
the **Manage** action preserves its owning route. Long endpoints and profile
IDs use controlled `overflow-wrap:anywhere`, not truncated values or a new
column-width contract. The existing shared table cells own vertical alignment
and responsive horizontal overflow; no provider data or evidence is changed.

Canonical direct-provider coverage columns for Kubernetes and MinIO are:

```text
Asset / Scope | Provider API | Metrics Source | Alert Source | Coverage | Actions
```

Canonical observability-provider coverage columns for Metrics Source and Alertmanager are:

```text
Consumer Asset | Environment | Primary Source | Consumer Binding | Coverage | Actions
```

Rules:

- the Hero eyebrow is `Operational Integration`;
- the primary action is `Register Connection`;
- Hero metadata uses `Registered Connections`, `Ready Connections`, and `Consumer Bindings`;
- the four overview metrics retain the same order on every provider and the fourth metric is always `Coverage Gaps`;
- the Integrations landing-page Provider Catalog shows registered count, ready count, real readiness percentage, and provider posture from persisted evidence;
- the shared provider Overview uses `N Indicators` and four visible KPIs, without the retired three-column `Integration Contract`, `Consumer Resolution`, or `Authority Boundary` footer cards or a duplicate Info Tip; provider authority and committed evidence boundaries remain in the established Coverage, Registry, and detail Guides;
- every provider front page exposes `Integration Coverage` and `Connection Registry` through the shared framed workspace tabs;
- `integration_workspace_tabs.html` is a semantic adapter only; framed tablist/button/badge/keyboard geometry remains owned by `framed_workspace_tabs.html`;
- provider-specific evidence belongs inside those two tabs rather than replacing the front-page hierarchy;
- Kubernetes and MinIO use the same direct-provider asset coverage table contract; their API labels and consumer evidence may differ, but their geometry may not;
- Metrics Source and Alertmanager use the same observability scope coverage component and only supply provider-specific semantics;
- empty state, populated state, filters, table header, and pagination retain one geometry; an empty provider page must not replace the registry with a provider-specific onboarding card;
- identity, endpoint, profile, selector, and source text uses controlled wrapping and a bounded horizontal table minimum rather than `table-fixed` truncation.

## Provider Registration Action Footer Contract

New Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor connection forms use one embedded registration-gate footer owned by:

```text
app/templates/integrations/components/_provider_registration_actions.html
```

The footer is part of the main connection form surface; it must not render as a detached rounded card below the form. Its desktop hierarchy is:

```text
Connection Test Required / Connection Verified        Cancel | Register Connection
short gate explanation
```

Rules:

- before a successful Test Connection, the state is `Connection Test Required` with `Complete Test Connection before registration.`;
- after successful Test Connection, the state changes in place to `Connection Verified` with `Verified connection payload is ready to register.`;
- the status block is a compact bordered surface with an operation-state icon, not a long plain helper sentence;
- `Register Connection` remains disabled through the canonical disabled button tokens until the signed connection proof is valid;
- `Cancel` and `Register Connection` use the shared action-button component and stack responsively on narrow viewports;
- provider registration pages must call `provider_registration_actions.render(...)` instead of copying their own footer markup;
- edit/save forms may retain their task-appropriate save action bar because the Test Connection registration gate applies only to new provider registration.

The retired sentence `Run Test Connection successfully before KAORI enables Register Connection.` must not be reintroduced as registration-footer UI copy.

**Vault provider Add/Edit parity (Human UAT #3384):** the HashiCorp
Vault connection form uses the same existing 8/4 responsive KAORI form
composition as Harbor and GitHub: Connection Identity, Endpoint & Access
with the canonical `connection_validation_header`, optional KV v2/PKI
metadata scope, and a shared `operational_toggle` for stored certificates
and enablement. The right column reuses
`_provider_registration_context.html` (workflow + related workspace),
not a stretched bullet-list card containing the form actions.

Vault's Test Connection still uses its **existing synchronous POST**
`action=test` route and produces an encrypted, requester/field-bound,
10-minute proof; it must not be silently replaced with an HTMX event
contract from another provider. Register uses the existing
`_provider_registration_actions.html` gate in the main form footer;
edit uses `components/form_action_bar.html`. Both prevent Save while
unverified, and any input/change clears the in-form proof and verified UI
state. Server-side `verified_secret` remains authoritative for expiry,
scope and tamper protection; the client UI is only an affordance.
Never prefill, echo or persist decrypted SecretID or transient Vault
access tokens. Preserve AppRole auth, allowed HTTPS origin, verified
TLS, existing KV/PKI opt-in semantics and Full Validation as a separate
post-save gate.


**Vault AppRole mount selection (UAT #3384):** the Add/Edit form must
distinguish an **authentication method** from its **mount path**. The
current Vault adapter supports AppRole only; changing the AppRole
mount's name does not enable a new auth backend. Reuse the native
`SelectField` / KAORI input pattern to offer `Default AppRole Mount
(approle)` and `Custom AppRole Mount`. The default needs no editable
path; choosing Custom reveals one labeled path field via the shared
Alpine `x-show` / `x-cloak` pattern, with server-side
`validate_auth_mount` still enforcing a single approved segment.
Existing connections with a custom mount reselect Custom on Edit; the
app must not decrypt SecretID for rendering. Switching back to Default
must ignore stale hidden custom path input and invalidate connection
proof; custom paths remain bound to the exact-input signed proof.
Do not offer Kubernetes, JWT/OIDC, or cloud-IAM authentication as
working form options until a separate approved adapter supplies their
credential, runtime, security and test contracts.

**Vault operational feedback (UAT #3384):** Vault's synchronous
Test Connection, Register, and Edit form actions must reuse the existing
canonical **Operational Toast + Activity Audit** service. Do not display
`operational_callout.render` above the Connection Identity section for
test success/failure: a form-level full-width status card misrepresents
ephemeral feedback as persistent provider readiness. Use
`record_operational_activity(..., queue_feedback=True)` with
`delivery_policy='audit_only'` for connection tests and rejected form
actions (one audited toast, without creating a new Notification Deck item).
Successful Register/Update already have the shared persistent event/toast
and redirect to canonical connection detail; never duplicate that feedback.

Validation failures, expired/mismatched 10-minute proofs, failed Vault
tests, storage errors, and unsupported form actions must produce safe,
bounded warning/error feedback without exposing raw provider responses,
RoleID, SecretID, access tokens or DB exceptions. Keep per-field errors
visible in the form and clear stale connection proof after a rejected
submission. Test Connection proves AppRole identity, **not** Full Validation.
Async Full Validation/Runtime progress belongs to the established
Jobs/Activity Center contract, not another synchronous success toast.

**Vault rejected form diagnosis (UAT #3384):** a Test Connection POST
that fails WTForms validation has **not** attempted the Vault API.
The shared Operational Toast must name only approved, human-readable
invalid field labels (for example `AppRole SecretID`), never raw submitted
values or validator/proxy error payloads. CSRF errors instruct the operator
to reload the form; unknown errors retain generic safe fallback. The
server keeps inline field validation errors and the Jinja form uses native
`autofocus` on the first invalid visible field after full-page POST.
Do not add a large inline notification or a new JavaScript-only error
component. For new connections, Test Connection always requires a fresh
SecretID even if a prior signed proof is submitted; only Save may reuse
the 10-minute user/field-bound proof without reposting a SecretID. Error
feedback does not assert that TLS or AppRole failed before Vault is called.

**Vault placeholders and section-level Guides (UAT #3384):** field
labels in Add/Edit stay concise and semantic. Use existing WTForms
`render_kw.placeholder` defaults for Connection Name, Description,
HTTPS Endpoint, Vault Namespace, RoleID and SecretID; existing mount
examples stay as form placeholders. Do not use placeholder text as a
credential or persisted value. In particular, an Edit SecretID remains
blank and clearly indicates that blank retains the encrypted credential.

The Approved KV v2 and PKI Mounts labels must **not** display
`(comma-separated)`; move that input syntax and least-privilege
requirements to the title-level `info_tip.render(..., variant='guide')`
inside **Optional Evidence Scope**. The AppRole default/custom mount
choice and SecretID lifecycle explanations belong in a separate
**AppRole Authentication** Guide. Remove redundant helper paragraphs
beneath those inputs while keeping inline validation errors visible,
the opt-in stored PKI warning in the operational toggle, keyboard/touch
Guide accessibility, and responsive natural wrapping. Do not add new
component patterns or hide validation blockers in a Guide.

**Compact Alertmanager registration guidance (UAT #4698):** keep the
Endpoint & Access subtitle, Registration Flow note, Related Operational
Workspace summary, and disabled-connection toggle description concise enough
for a natural single desktop line at the approved split-panel width.
The shared `connection_validation_header`, `provider_registration_context`
and `operational_toggle` continue owning layout and semantics; shorten
provider-owned copy rather than adding `whitespace-nowrap`, truncation,
smaller text, or custom layout. The flow still explicitly requires Full
Validation before consumer bindings, while disabled connections remain
persisted but excluded from scope resolution. Narrow/mobile layouts and
additional initial-cluster context may wrap naturally.

**Compact Observability edit guidance (UAT #4709):** Prometheus, Thanos Query,
and Alertmanager **edit** forms share the existing Registration Context UI.
Their Flow Note reads `Saved changes require successful Full Validation.`,
and the related workspace summary uses the provider-specific concise
`Review <provider> readiness and bindings.` wording. The Save Changes step
still explicitly marks readiness as Validation Required; it is not a
substitute for Full Validation evidence or downstream Binding Validation.
The Thanos Query provider catalog description is shortened to
`PromQL queries with long-term retention.`; the existing Prometheus HTTP
adapter, PromQL query language, and historical query horizon remain defined
by the catalog and visible in the provider contract metadata. Use short
factual copy rather than page-local nowrap, clipping, or micro-typography.
Long provider identifiers and mobile content may wrap naturally.

### Evidence density and Copy actions (UAT #4716)

On Alertmanager Configuration, the Alerting Authority helper describes
provider-owned routing/delivery and binding-scoped consumer use in two
natural desktop lines. The lifecycle Retained Evidence helper is one compact
line describing runtime/job history and Activity Audit persistence. For
Alertmanager binding validation, a successful governed selector with no
matching active alerts uses a short **display-only** summary; the complete
`row.validation_message` stays persisted and available through the native
title and assistive text. Do not alter the committed validation result or
present absent payload-label evidence as observed.

The shared `_binding_validation_result.html` owns display of the exact
`technical_checks[].query` string. Technical query content uses a
monospace bounded horizontal code region, visually separated from explanation,
with one Copy button per query using existing `clipboard.js` delegated
`data-kaori-copy-*` primitives. Preserve literal query syntax and keyboard
access; do not add inline JavaScript or page-wide horizontal scrolling.

Metrics Source Effective Consumer Resolution keeps its full-width workspace,
scope pagination and disclosure contract. Within each expanded consumer,
the Required Capability Contract is a compact wrap-friendly capability
strip, followed by a row-based list of source candidates with exact
identity, role/priority, selected/eligible/skipped status, decision reason,
and binding-evidence handoff. No tall blank companion card, no independent
provider authority, no new resolution evaluation, and no filtering of
ineligible candidates.

**MinIO six-panel Visual UAT refinement (#4722):** the MinIO Connection
Registry uses the same six-column shared colgroup and top-aligned row hierarchy
as Kubernetes/Alertmanager; when the connection and managed asset share the
same display name, the subdued second line states `Object Storage System`
rather than repeating the title. The Binding cell uses the canonical
`metadata_label(count_text(row.binding_count, 'Binding'))`; full endpoint,
compatibility profile, release, readiness, Manage, filters and pagination are
unchanged. Compact MinIO registration/edit context and Runtime/Inventory
summaries must preserve the registration-vs-validation boundary, connection
revalidation, asset-scoped source bindings, and committed inventory timestamp
and stale-source warning. Target one natural desktop line for registration,
runtime, access and edit helpers, two for Inventory decision metrics. Mobile
may wrap; do not add nowrap, text clipping or an independent typography system.
The Metrics Source Scope Final Lock explicitly verifies the current
`Bindings & Consumers → View More` evidence handoff, without copying technical
missing-capability details into source scope. Shared Observability template
formatting and regression tests follow existing djlint/Ruff gates.

**Harbor Connection Registry / connection-form UAT (#4730):** the Harbor
Registry follows the same six-column top-aligned KAORI row hierarchy as MinIO
and Alertmanager. Keep full endpoint, environment, API v2.0, compatibility
profile, detected version, readiness, Manage route, and independent filter /
pagination state. Its binding count uses the shared compact `N Bindings`
metadata label; the title and assistive text preserve the fact that those
associations are Metrics Source bindings. Registration proves access, not
provider readiness; changes reset readiness until Full Validation is rerun.
Both Register and Edit right-hand Flow/Related Workspace surfaces use short
provider-owned copy and the existing shared context component. MinIO
Access Contract helper should occupy approximately two desktop lines without
sacrificing encrypted-secret and governed S3-discovery semantics. Mobile
wraps naturally; never add nowrap, clipping, smaller typography or another
registry component to force line counts. Scoped source checks and pre-existing
formatter/test drift are handled in the corresponding UAT issue.

**Registry domain Consumer Bindings asset ownership (#4734):** `Registry`
owns the canonical `registry_instance` asset type, matching the existing
consumer asset catalog and Harbor connection identity metadata. The shared
domain binding projection includes source-owned Metrics Source/Alert Source
`IntegrationBinding` records when their `asset_type` is `registry_instance`
and their `asset_key` points to a Registry connection. The binding count,
provider filter, row list and existing five-row pagination all derive from
those same committed records. Do not count the Harbor provider itself as a
consumer, duplicate a provider's source bindings, infer associations from a
connection name, or fetch live provider evidence to populate this table.
An Observability binding targeting Kubernetes or Object Storage remains
in that asset owner's domain; only bindings targeting `registry_instance`
belong to the Registry domain. An unbound Registry asset must continue to
render the existing empty state.

## Provider Registry Contract

Metrics Source and Alertmanager registries share:

- one registry shell;
- Search plus provider-specific filters;
- five-row default and `5 / 10 / 25 / 50` page sizes;
- `Showing a–b of n` footer;
- explicit full-page `href` and owning-panel HTMX URL;
- one consistent identity and action geometry;
- readiness, compatibility, binding count, and factual provider fields;
- one empty state.

Provider-specific evidence remains explicit. Metrics Source retains provider/adapter/query-contract evidence. Alertmanager retains deployment type and notification-specific evidence.

## Coverage Contract

Provider coverage uses the shared coverage component and the same pagination ownership as provider registries. Normal links always resolve the complete provider page; HTMX requests replace only the coverage panel.

**Tabular Coverage filtered Results label (UAT #4679):** Kubernetes, MinIO,
Harbor, GitHub and the shared Metrics Source / Alertmanager Coverage surface
pass the authoritative `coverage_pagination.total_items` into
`provider_registry.registry_header(..., result_count=...)` (the shared
`integration_coverage.render` uses its `pagination.total_items` parameter).
The existing `table_label.result_count` renders `1 Result`, `0 Results` or
`N Results` immediately after the title Guide, matching Connection Registry.
The count is the filtered total **before pagination**, never `rows|length`,
the selected-tab badge, or the provider registration count. Filters and HTMX
re-render the same header with the updated total. GitHub already implements
this pattern and needs no duplicate. Vault's non-tabular Source Qualification
Boundaries are explanatory, not a query-results registry, and must not gain a
misleading result count.

**Connection Registry filtered Results parity (UAT #4693):** all seven provider
Connection Registries display the same canonical `N Result(s)` immediately
after their title Guide using `pagination.total_items`, not a page row count.
Kubernetes, MinIO, Harbor and GitHub already pass that value into the shared
`provider_registry.registry_header`; Metrics Source and Alertmanager also
pass it explicitly. Vault keeps its approved
`table_ui.inventory_block_header(..., title_extra=header_guide,
result_count=pagination.total_items)` without a second shared Guide. For
Metrics Source and Alertmanager, filters and pagination **replace the owning
registry card** with HTMX `outerHTML` (existing `app/integrations/routes.py`
card-target dispatch) rather than replacing only the table content: the
header result count, filters and visible rows must reflect the same committed
filtered pagination after every operation. Reuse the existing card IDs and
loading indicator, preserve the active tab and query parameters; do not add
OOB counters, page-local count pills or new provider requests.

Coverage status is not provider runtime health. `Covered`, `Uncovered`, missing binding, validation-required binding, and incompatible source remain distinct states.

## Runtime Overview Contract


- Integration Runtime Overview reserves a dedicated action column wide enough for the canonical shared `View More` control; do not compress the action column until the button clips or overlaps the table boundary.
- Runtime Observation `Diagnostic Review` presents status first, technical evidence in a bounded neutral evidence surface, and `Recommended Action` as one shared KAORI guidance surface. Failed/blocked provider observations must not use a bare left-border recommendation treatment or provider-specific remediation styling.
Runtime Overview separates:

```text
Bright Summary Metrics
Provider / Health / Readiness Filters
Bright Runtime Records
Shared Pagination
```

Health, Provider Core Validation readiness, and consumer Binding Validation are separate signals. A healthy runtime observation does not imply provider Core Validation or consumer eligibility.

## Semantic Status Contract

Global semantic rendering is owned by:

```text
app/templates/components/table_label.html
```

Integrations uses `integration_status(...)` only as an adapter for provider-specific labels and icons. Canonical states include:

```text
Ready
Validation Required
Compatible
Compatible With Warnings
Unsupported Version
Capability Mismatch
Not Observed
Legacy Fallback
Uncovered
```

Backend services emit semantic state keys and factual labels. They must not emit Tailwind classes as a presentation API.

## Compact Label Role Contract

Integrations follows the global label decision from `components/table_label.html`. The least visually heavy representation that preserves meaning is required.

```text
Operational state in a sparse card/header? → status_label (text only)
Operational state repeated in a table/list? → status_indicator_label (semantic dot)
Context, scope, provider type, category, or count? → metadata_label
Exceptional security/eligibility/high-attention state? → special_label
Ordinary value, timestamp, version, name, or count in a sentence? → plain text
```

Icon rules:

- Lucide icons are permitted in metadata labels only when the icon adds independent context, such as scope, provider, source, time window, or externally linked identity.
- Counts, lifecycle words, readiness states, provider names beside an existing provider icon, and repeated table statuses do not receive Lucide icons.
- A semantic dot from `status_indicator_label(...)` is a scan aid, not a decorative icon.
- `integration_status(...)` must choose `display='text'` or `display='indicator'` on newly touched overview/table surfaces. `display='icon'` is retained only for an audited provider-specific exception.
- Icon + border compact labels are reserved for `display='special'` and must represent an exceptional posture, security boundary, or eligibility gate.

Integration Overview is the reference implementation: scope metadata may carry a filter icon, count metadata remains iconless, provider lifecycle/readiness uses text or dot labels, and runtime table states use dot labels.


Kubernetes Integration applies the same roles:

- connection, registry, capability, runtime, inventory, binding, and history statuses use `display='indicator'` when repeated or scanned alongside peer records;
- TLS verification uses `display='special'` because it is a transport-security boundary;
- compatibility profile, environment, provider/source identity, and other context may use `metadata_label(...)` with an icon only when no adjacent identity icon already provides that context;
- requirement levels, counts, capability totals, retained-report counts, and lifecycle values use iconless metadata labels or plain text;
- a status shown in a section header is not repeated again as a decorative metadata chip in the same visual block.

## Technical Evidence Contract

Capability and validation evidence follows a stable order:

1. capability identity and requirement level;
2. semantic result;
3. observed evidence;
4. success criteria;
5. operational impact;
6. source owner;
7. remediation;
8. optional runnable technical check.

Runnable commands or expressions use technical-value presentation. Explanatory prose remains normal KAORI typography. Technical matrices may use horizontal scrolling only where preserving side-by-side column comparison is operationally necessary.

## Runtime History Contract

One shared runtime-history component owns:

- summary metrics;
- immutable observation records;
- health, readiness, compatibility, diagnostics, and drift evidence;
- five-row default;
- `5 / 10 / 25 / 50` page size;
- full-page and HTMX pagination ownership;
- a lifecycle-management action when permitted.

Provider routes pass the required context directly to:

```text
app/templates/integrations/partials/_runtime_history.html
```

Provider-local presentation wrappers are prohibited.

**GitHub canonical Runtime & History (#5403).** GitHub uses the shared immutable observation history, exact canonical installation/provider/adapter scope, and the shared Runtime Evidence surface (`integrations/components/_runtime_evidence.html`, also reused by Harbor). The current runtime badge and diagnostics use only committed observations explicitly marked `runtime_refresh`; Full Validation and older unclassified observations remain historical records and never imply a recent health refresh. New GitHub worker snapshots carry operation and available JobExecution ID; do not backfill historical provenance. Existing provider scoring and authorization remain unchanged. A new Runtime Refresh may be required before current posture is observed. Configuration changes that reset validation also invalidate current runtime observation eligibility using a UTC cutoff; historical observations remain immutable. The shared history supports five-row default, filters, View More and permission-gated lifecycle action. Recent Runtime Observations and Signed Webhook Deliveries share one framed evidence workspace with client-side tabs (history is default). Both remain independently scoped and paginated, with one visible registry at a time. Use the shared framed tabs and nested URL selection (`runtime_view`) without changing the outer `tab=runtime`; keep the history target mounted for Runtime Refresh OOB updates. The webhook registry is transport evidence, not runtime history or inventory. Following operator review of #5405, no provider-local Recent Jobs or Execution References registry is permitted: Operations Center → Jobs is the authoritative execution workspace. Runtime observation details retain immutable JobExecution IDs; a bounded lookup of the visible page's exact persisted references, verified against canonical installation scope and operation, enables a link to the Jobs registry by public ID only for users with `jobs.view`. Missing, inaccessible or retained-only job IDs remain plain text; never delete JobExecution records to remove presentation redundancy. Apply this boundary to all Integration providers. Runtime Refresh HTMX updates the history out of band without replacing the transport registry.

Full-page pagination must preserve route path arguments and open the owning workspace tab. HTMX pagination must call the partial endpoint and replace only the runtime-history region.

## Binding Contract

Source Readiness, Binding Validation, and Effective Resolution are separate evidence boundaries. A binding must not appear operational merely because the reusable source is Ready.

Long selectors, source identities, and scope keys use controlled wrapping. Unexpected persistence failures must record sanitized user-facing Activity Audit evidence and preserve the original stack trace with application exception logging.

## Kubernetes Front-Page Coverage Contract

Kubernetes front-page `Integration Coverage` follows the same direct-provider asset coverage table used by MinIO. It reports the Kubernetes API plane and downstream metrics/alert consumer coverage without introducing a provider-only card hierarchy.

Detailed readiness-path evidence remains valid Kubernetes-specific evidence, but belongs to Kubernetes connection detail, capability, validation, or runtime workspaces where it does not alter the front-page information architecture. The front page must not introduce a provider-only giant card layout.

## Kubernetes Registry Navigation Contract

Kubernetes connection detail pages return to the canonical Kubernetes Integration registry via `integrations.kubernetes`. The legacy `cluster.list_clusters` endpoint is not part of the current cluster blueprint and must not be referenced by active Integration templates. The visible action label is `Back to Registry`, matching the parent workspace and avoiding an invalid Flask URL build at render time.

## Action Contract

- Test Connection is synchronous and verifies submitted draft settings.
- Provider Core Validation is asynchronous and authoritative only for
  provider-owned compatibility/capability evidence; it must remain
  consumer-neutral.
- Binding Validation is asynchronous and asset-specific. It resolves the
  consumer profile, selector, and functional evidence required by that binding.
- Consumer eligibility combines provider-owned execution capability evidence with asset-specific Binding Validation evidence. Provider readiness alone is insufficient, and Binding Validation must not duplicate provider-core transport capability ownership.
- Provider **Full Validation is core-only**. It may validate provider runtime compatibility, transport/API contracts, and provider-owned capability evidence, but it must not enqueue or refresh consumer bindings implicitly.
- **Binding Validation is the source of truth for consumer capability evidence.** Kubernetes and Object Storage bindings own selector identity, metric/alert contract evidence, retention/horizon checks, and the resulting binding status. Exact binding results stay in `Bindings & Consumers` behind `View More`; provider Capability Registry remains provider-core only.
- Long-running Integration operations use the shared terminal-aware poller. Poll endpoints return `no-store`, terminal Celery state ends UI polling even if durable job reconciliation needs repair, and a terminal poll response emits `kaori:notifications-changed` so Notification Deck posture refreshes without a manual page reload.
- Runtime Refresh is asynchronous and lightweight.
- Save, remove, and delete operations repeat guardrails in the service boundary.
- Every outcome records durable Activity Audit evidence and persistent feedback.

## Responsive Contract

- Avoid horizontal scrolling for registries when responsive records preserve all evidence.
- Technical matrices may scroll only when column comparison is essential.
- Long endpoints, selectors, capability names, and profiles use controlled wrapping and title/detail disclosure.
- Arbitrary micro typography, raw palette utilities, and page-local semantic badges are prohibited.
- Primary metrics remain bright even when their semantic state is Warning or Critical; severity is carried by labels and operational copy.

## Deliberate Technical-Evidence Scrolling Exceptions

Canonical provider and capability registries must not force desktop horizontal scrolling. Internal scrolling is reserved for evidence whose exact side-by-side or literal syntax must be preserved, such as long PromQL/API requests, YAML/code blocks, or an explicitly documented dense technical matrix.

The Kubernetes Capability Registry is not an exception, and the Minimum Validation RBAC example is tabbed rather than side-by-side. Any technical evidence scroll container must remain bounded inside its owning surface and must never force the entire page to scroll.

## Final Lock Ownership

The final frozen contract is documented in `docs/design/KAORI_INTEGRATIONS_LOCK_V1.md` and enforced by `scripts/verify_integrations_final_lock.py`. Structural changes to locked Integration workspaces require a coordinated documentation, verifier, and regression-test update; page-local exceptions are not accepted.

## Review Checklist

- [ ] Primary evidence is bright.
- [ ] Interpretation/remediation is darker.
- [ ] Health, readiness, compatibility, capability, and coverage remain separate.
- [ ] Semantic labels resolve through the global table-label component.
- [ ] Pagination preserves route arguments, active tabs, filters, and HTMX ownership.
- [ ] Normal navigation never opens a partial-only template.
- [ ] Every mutation has route, permission, service guardrail, Activity Audit, feedback, and exception-logging coverage.
- [ ] Provider-specific evidence remains factual after reuse.
- [ ] Empty, disconnected, not-observed, and validation-required states render without live provider access.

## Dark Mode Brand Allocation

Integration workspaces use semantic design tokens only. Brand Violet is an identity cue, not a status color.

```text
Light mode identity icon  → bg-kaori-soft + text-kaori-primary
Dark mode identity icon   → bg-kaori-soft + text-kaori-accent
Status / health / warning → semantic status tokens
```

Rules:

- provider, section, and resource identity icons use Violet in light mode and Lavender Accent in dark mode;
- `text-kaori-primary-dark` must not be used as a dark-mode identity treatment;
- normal white/light surfaces use `bg-surface-card`, `bg-surface-subtle`, and outline tokens so the same template remains valid in dark mode;
- raw `violet-*`, `purple-*`, `slate-*`, or fixed hex colors are prohibited for normal Integration content;
- semantic Green, Amber, Red, and Slate remain reserved for operational state, never provider/category identity;
- primary buttons may remain brand Violet in both modes because the brand token itself changes for dark mode.

The repository dark-mode verifier is part of the Integration regression gate.

## Single-Line Compact Label Contract

Compact KAORI labels are one-line by default. The shared `components/table_label.html` macros own this behavior through `whitespace-nowrap`.

Use wrapping only when the caller explicitly opts into `metadata_label(..., wrap=true)` for a genuinely long technical identifier. Do not allow compact state labels such as `Committed Snapshot`, `Guardrails Passed`, `Validation Required`, or `Not Observed` to stack word-over-word because a surrounding column is too narrow; widen/rebalance the owning layout instead.

## Recent Runtime Observation Detail Contract

Kubernetes, Metrics Source, and Alertmanager use one shared runtime-history surface and one shared detail dialog:

```text
app/templates/integrations/partials/_runtime_history.html
app/templates/integrations/components/_runtime_observation_modal.html
app/static/js/native_dialogs.js
```

`View More` opens a centered native `<dialog>` in the browser top layer. Provider-local expandable runtime-history detail rows are prohibited. This prevents HTMX filter swaps from carrying stale expanded-row state and guarantees the same detail composition across all providers.

The runtime-history workspace uses a compact `Observation Posture` strip before the table so Ready, Attention, Blocked, and Not Observed records can be scanned without reading every row. The strip remains a summary of persisted records, not a live provider-health inference.

`View More` is a shared Integration record action from `integrations/components/_record_actions.html`; Capability Registry and Recent Runtime Observations must not maintain separate button styling. The action reuses the canonical KAORI table-action primitive (`table_ui.action_classes()`): compact rectangular geometry, neutral default surface, controlled Violet hover/focus emphasis, and a quiet trailing `chevron-right`. Avoid oversized `h-9` registry buttons, `panel-top-open` iconography, or page-local action classes.

The runtime observation dialog uses the shared `integrations/components/_record_detail_modal.html` with `size='standard'`. It is content-sized and decision-first, and its body hierarchy mirrors Kubernetes Capability Registry detail:

1. `Runtime Decision` — effective persisted posture, concise primary summary, and status;
2. `Observation Snapshot` — observed time, trigger, latency, capability snapshot, and compact readiness metadata;
3. standalone observation detail only when it is not already represented by diagnostic evidence;
4. Kubernetes lifecycle boundary when applicable;
5. capability evidence or persisted drift when applicable;
6. `Diagnostic Review` — the authoritative location for detailed provider evidence and Recommended Action.

Current-page runtime copy remains concise. When lifecycle or compatibility detail is longer than its compact summary, reuse `components/info_tip.html` so desktop hover and click/touch/keyboard can expose full persisted detail without expanding the row.

The dialog shows immutable persisted evidence only. Do not infer live health, add nested disclosures, or restore a provider-specific modal shell. Native dialog controls remain shared.
## Provider Binding Workspace Layout

Metrics Source and Alertmanager place binding decisions and consumer resolution on full-width surfaces. Persistent decision side rails are prohibited when the same facts can be summarized horizontally.

```text
Binding Summary
Bound Kubernetes / Operational Scopes       ← full width
Binding Decision                            ← horizontal full width
Effective Consumer Resolution               ← full width
Connection Lifecycle                        ← full width
```

This avoids squeezing selectors, preference, validation, effective-resolution, consumer evidence, and lifecycle actions beside a narrow decision rail. Source Readiness, Binding Validation, and Effective Resolution remain independent states. Candidate-level consumer evidence may remain expandable because it is genuinely deeper detail; the primary resolution row must stay readable without expansion.

## Toast Countdown Contract

Self-dismissing operational toasts use one compact countdown bar rather than a full-width semantic accent.

Ownership:

```text
app/templates/components/operational_toast.html
app/static/js/operational_toasts.js
```

The countdown bar:

- is brand Violet and uses the dark-mode brand token in dark mode;
- animates from full to empty with Web Animations API when available;
- uses a forced-layout CSS transition fallback for HTMX/OOB inserted toasts;
- pauses on hover and keyboard focus and resumes from the remaining duration;
- is cancelled when the toast is manually dismissed;
- does not replace semantic status labels or Activity Audit persistence.

## DRY Ownership Rules

Integration UI changes must prefer shared ownership in this order:

1. global primitives (`components/table.html`, `components/table_label.html`);
2. Integration adapters/components (`integrations/components/*`);
3. provider-specific template content only when the evidence contract differs.

Do not copy runtime observation modals, dialog JavaScript, semantic label geometry, provider-registry table geometry, or toast lifecycle logic into Kubernetes, Metrics Source, or Alertmanager templates.

## Final Refinement Guardrails — 2026-08-07

The final Integration refinement preserves the last approved KAORI workspace behavior and treats regressions to older inline/expanded layouts as defects.

- **Minimum Validation RBAC Example** opens its complete baseline and optional Secret-reader YAML in a modal. The summary card remains compact; large RBAC manifests must not expand the manage workspace inline. Inside the modal, `Baseline Validation Reader` and `Optional Secret Reader` are separate KAORI-style tabs so only one large YAML manifest is visible at a time. Each tab owns its own copy action, scope metadata, bounded code viewport, and access-boundary guidance. Do not render both manifests side-by-side or as two long stacked code blocks.
- **Setup Reference Placement** is one shared Configuration rule, not a provider-local layout. Compact setup references such as `Minimum Validation RBAC Example` and `Minimum Metrics Validation Example` live inside the Configuration contract body after Operational Flow/Operational Context and immediately before the workspace footer. Shared provider configuration contracts expose a setup-reference slot for this purpose; provider pages must not append a detached reference card after the contract.
- **Minimum Metrics Validation Example** reuses the same compact-summary → modal → integrated-tab interaction hierarchy as the RBAC reference without creating a second tab style. `Prometheus / Thanos Identity` documents the mandatory query-visible `cluster=<stable-cluster-name>` binding identity, including direct-Prometheus scrape relabeling and the matching external label required to preserve that identity through Thanos. `Node Filesystem Relabel` documents the mandatory `node=<Kubernetes Node.name>` filesystem identity and matching size/available mountpoint pair. Large YAML examples remain inside bounded modal code viewports with copy actions. Provider Readiness stays concise. General Validation contains provider-core capability evidence only. Binding Validation is the source of truth for consumer capability evidence, and exact missing source labels, metric labels, query evidence, retention/horizon checks, pairing failures, and remediation stay with the corresponding binding behind `View More`. Bindings that have never completed validation remain `Validation Required` in Bindings & Consumers and must not be inferred as Ready or Missing by provider validation.
- **Kubernetes Runtime Health & Diagnostics** uses two full-width surfaces only: horizontal `Runtime Decision`, followed by `Runtime Evidence`. Runtime Decision merges Runtime Posture, Current Runtime Gate, Validation Readiness, Observation Context, Primary Finding, and Next Operational Action. Runtime Evidence merges the lifecycle contract and concise diagnostic rows into one evidence workspace. Do not restore Runtime Snapshot, separate Lifecycle/Diagnostic cards, or a sticky Runtime Decision rail. Current-page error copy is concise; detailed provider errors and remediation belong to the Recent Runtime Observations modal. Runtime health must never be inferred from connection or validation state.
- Pagination nouns shown to operators use Title Case, including `Scopes` and `Connections`.
- **Metrics Source Validation & Query Contract** keeps the registry compact. The `Contract` cell shows only the contract category; source owner, criteria, technical evidence, complete PromQL, impact, and recommended action belong in the shared record-detail modal opened by `View More`.
- **Alertmanager Validation & Capability Matrix** follows the same modal-detail contract. API request evidence and remediation must not expand as an inline table row.
- **Alertmanager Validation & Capability Matrix** uses one horizontal `Validation Decision` surface above a full-width canonical KAORI capability table. The registry uses shared table/filter/loading/pagination primitives, defaults to 5 rows with 5/10/25/50 choices, numeric pages, Previous/Next, and `Showing x–y of z Capabilities`. `View More` is decision-first and keeps full API request evidence in Technical Verification without repeating the same evidence across multiple cards. Persistent Validation Decision side rails and forced desktop horizontal scroll are prohibited.
- `View More` for persisted runtime observations and validation/capability registries uses the shared/native dialog pattern. Inline disclosure remains allowed only for intentionally local supporting evidence that is not a registry record-detail workflow.
- **Kubernetes Capability Registry `View More`** uses the shared compact native dialog and grouped capability detail macros (#5387). Preserve the selected API/resource/verbs facts, API Serving, Resource Discovery and Effective Authorization evidence, provider decision/status, scoped impact and next action, and explicit Evidence Boundary. The Verification Command remains visible when a selected contract exists, with scope/stability/identity metadata; otherwise render the existing safe unavailable state. Do not nest another disclosure/accordion or invent a command.
- **Kubernetes capability workspace** renders `Kubernetes Capability Readiness` through the same shared `integrations/components/_capability_readiness.html` surface used by Metrics Source and Alertmanager. Coverage, the three evidence metrics, Operational Gate, Evidence Boundary, and Next Operational Action therefore share the same light/dark tokens, spacing, icon treatment, and divider geometry across all three providers. Kubernetes supplies provider-specific API/RBAC data only; do not reintroduce a page-local readiness/decision surface. The `Capability Registry` remains full-width with separate `Capability`, `Resource`, `API Contract`, `Requirement`, `Status`, and `Details` columns.

- **Capsule Cluster RBAC summary placement and disclosure** — In Kubernetes `Validation & Capabilities`, the governed ClusterRole prerequisite section appears **before** the full validation/capability workspace so an operator selecting 50 Capability Registry rows can access **Check RBAC** and inspect committed role posture without scrolling past the table. Keep the RBAC title, overall status, cluster identity, checked time and authorized Check action always visible. Reuse the native `details/summary` disclosure pattern to display compact role counts and Show/Hide Details; **verified four-role Ready defaults collapsed**, while Not Checked, Missing, Conflict, Failed or incomplete evidence defaults expanded. The three summary metric cards, versioned role evidence, safe remediation and approval-gated Bootstrap remain inside that disclosure. Do not hide failed state behind a collapsed default, change `[data-capsule-rbac-bootstrap]` scoped HTMX targeting, replace the committed provider evidence with live requests, or introduce a duplicate modal/accordion component. The upper Capability Registry retains its independent default-five pagination, filters and native per-record `View More` boundary.

- **Provider readiness metadata** uses a concise `Profile · <key>` identity label. Metrics Source, Alertmanager, MinIO, and future providers must not stack redundant `Compatibility`, `Core Profile`, or `Product` pills beside capability coverage; compatibility/product detail belongs in the validation evidence or provider configuration surface.
- **Kubernetes Capability Registry table** uses the canonical KAORI table, filter, loading, and pagination primitives. Default page size is 5 with 5/10/25/50 choices; the footer uses `Showing x–y of z Capabilities`, numeric pages, Previous/Next controls, and local filtering resets to page 1. The full-width table uses fixed proportional columns without a forced minimum width or desktop horizontal scroll.

- **PromQL Capability Registry** follows the canonical KAORI data-table contract: shared table/filter/pagination primitives, default 5 rows, 5/10/25/50 options, numeric pages, Previous/Next controls, and `Showing x–y of z Capabilities`. Filtering resets to page 1. `View More` uses the shared provider capability-detail architecture: Capability Contract → Validation Evidence → Operational Decision → Technical Verification → Evidence Boundary. Evidence must not be repeated across multiple modal cards.
- **Capability Registry loading ownership** uses one visible loading bar inside the registry header and the validation form targets that exact shared indicator id. Do not maintain a second hidden header indicator with a different id.
- **Metrics Source Binding Decision** is a full-width horizontal decision surface. Resolution posture, resolver contract, metrics identity boundary, and next action must not live in a sticky right rail. `Effective Consumer Resolution` and `Connection Lifecycle` follow below at full width. Destructive deletion remains secondary to the lifecycle explanation and must be disabled with KAORI disabled-state styling while guardrails block removal.
- **Alertmanager Runtime Health & Diagnostics** uses two full-width surfaces: horizontal `Runtime Decision`, then `Runtime Evidence`. Runtime posture, gate, validation readiness, observation context, primary finding, and next action are consolidated in the decision surface. Endpoint context and concise diagnostics live in Runtime Evidence. Do not restore a sticky Runtime Decision rail; detailed provider errors belong in Recent Runtime Observations rather than being duplicated in the current workspace.
- **Alertmanager Binding Decision** is horizontal and full width. Source readiness, binding counts, resolver contract, alert-identity boundary, and next action are summarized once. `Effective Consumer Resolution` remains full width; candidate evidence may use local disclosure because it is genuinely deeper detail. `Connection Lifecycle` is a horizontal guardrail surface with a secondary destructive action, not a solid-red full-width CTA.
- **Inventory & Lifecycle workspace** uses one horizontal `Inventory & Lifecycle Decision` surface instead of a persistent right rail. Snapshot freshness, evidence coverage, retention, lifecycle gate, removal/retention boundaries, and the next lifecycle action belong in that full-width decision box. `KAORI Operational Consumers` and `Bound Observability Sources` then use the full content width below it. Do not restore the old 28–30rem sticky `Inventory Decision` side panel.
- Self-dismissing operational toasts initialize their countdown at `scaleX(1)` so HTMX/OOB insertion cannot render an apparently empty timer before JavaScript scheduling starts.

Regression ownership is enforced in `tests/contracts/integrations/`, including `test_integrations_final_refinement_20260807_contract.py`.


## Connection Registration Dark Mode

Connection add/edit workspaces for Kubernetes, Metrics Source, and Alertmanager follow the global neutral-first dark-mode contract. The canonical Hero remains the only gradient surface. Ordinary cards below the Hero use `surface-card`, `surface-muted`, or `surface-elevated`; Bright Violet is limited to primary actions, focus, links, compact icon accents, and selected metadata.

The shared `related_page_card.html` follows the canonical **soft Violet contextual-surface** treatment in both themes. The card uses `bg-kaori-soft`, controlled Violet border/icon/eyebrow emphasis, normal `content-primary` / `content-secondary` typography, and a neutral `surface-card` boundary callout. Solid Violet is reserved for the primary relationship action and interactive emphasis; the full card must not use a solid/deep Violet background. This rule applies globally to every Related Page Card usage, including `Related Operational Workspace` on provider registration/edit flows. Registration flows, guide cards, validation headers, and expandable references remain neutral and use Accent Violet only for compact icons or step markers. Secondary validation/cancel controls use `components/action_button.html` so dark hover becomes solid Violet with white text instead of low-contrast Violet-on-translucent-Violet.

### Provider Capability Registry Loading and Interaction

Metrics Source `Query Capability Registry` and Alertmanager `Alert Management Capability Registry` follow the same interaction contract as `Recent Runtime Observations`:

- Search, filter, Rows, Previous/Next, and numeric pagination are server-backed HTMX interactions.
- Every registry owns exactly one shared `components/loading_bar.html` indicator directly below its registry header.
- Every registry request targets that same indicator with `hx-indicator`; synthetic Alpine timers or page-local loading state are prohibited.
- Server-side filtering and pagination use `app.integrations.capability_registry.build_capability_registry_view` and the canonical `(5, 10, 25, 50)` pagination contract.
- Registry content swaps with `outerHTML`, keeping filters, table, pagination, loading state, and current-page detail modals in one reusable partial boundary.

## Provider Capability Matrix Alignment

Metrics Source and Alertmanager validation workspaces follow the Kubernetes `Compatibility & Capability Matrix` composition. For Metrics Source, the provider-level matrix is intentionally consumer-neutral; Kubernetes, MinIO, and future exporter/domain evidence belongs to the corresponding asset binding rather than the shared provider state:

- **Alertmanager provider validation is consumer-neutral.** Provider Core Validation owns Alertmanager product/version compatibility plus Status, Alerts, and Silences API v2 evidence. Kubernetes, MinIO, infrastructure, and future alert payload semantics belong to `IntegrationBinding` consumer profiles such as `kubernetes-alerts-v1` and `object-storage-alerts-v1`. A non-global binding requires an alert identity selector; missing or malformed consumer evidence may affect that binding but must not mutate Alertmanager provider readiness.
- **Alertmanager binding tables expose Consumer Profile explicitly.** The registry shows Consumer Asset, Alert Identity, Consumer Profile, role/priority, Binding Validation, Effective Resolution, and Actions. Provider-wide active-alert payload fields are not presented as Core Validation capabilities.
- **MinIO mirrors Kubernetes as an asset-owner provider while preserving the shared provider shell.** Its list Hero says `MinIO Integrations`, primary action says `Register Connection`, and provider details use `Configuration`, `Validation & Capabilities`, `Runtime & History`, and `Inventory & Lifecycle`. The lifecycle workspace inventories the canonical `object_storage_system` asset plus its bound Metrics Source/Alertmanager sources read-only; binding creation/removal belongs to the Observability source workspace. Deleting MinIO removes the managed asset and bindings that target it without deleting reusable Metrics Source or Alertmanager connections.

- one validation header with the canonical shared loading bar;
- one horizontal provider capability-readiness surface before the registry;
- coverage progress and three compact provider-specific evidence metrics;
- an integrated operational-gate / evidence-boundary / next-action strip;
- one full-width server-backed capability registry below the summary;
- no persistent `Validation Decision` side rail or duplicate decision card;
- capability detail remains behind the canonical `View More` modal boundary.

The capability summary is owned by `integrations/components/_capability_readiness.html` for Kubernetes, Metrics Source, and Alertmanager so color, spacing, dark-mode behavior, evidence-boundary layout, and operational-action treatment cannot drift independently.

## Provider Runtime Alignment

Metrics Source and Alertmanager `Runtime Health & Diagnostics` use the Kubernetes runtime information architecture:

- one full-width `Runtime Decision` surface;
- Runtime Posture, Current Runtime Gate, Validation Readiness, and Observation Context as peer facts;
- one compact `Operational Response` containing Primary Finding, Next Operational Action, and Evidence Handoff;
- one full-width `Runtime Evidence` surface for provider contract context and concise diagnostic summaries;
- no sticky/right-side Runtime Decision rail;
- long diagnostic detail and remediation belong to `Recent Runtime Observations -> View More`;
- the runtime observation modal must suppress a top-level observation message when it repeats a diagnostic detail already shown in `Diagnostic Review`.

The provider decision shell is owned by `integrations/components/_runtime_decision.html`. Provider-specific runtime templates supply only context values and evidence rows.

### Capability Registry detail interaction

**Shared capability evidence presentation (#5387, following #5369).** All seven Integration Capability Registry families reuse `integrations/components/_provider_capability_detail.html`: Capability Contract and semantic status → Validation Evidence → Operational Decision → Technical Verification (or provider-specific Verification Command) → Evidence Boundary. GitHub, Metrics Source (Prometheus/Thanos), Alertmanager, Harbor and MinIO use the same `content` macro without presentation selectors. Kubernetes and Vault supply their existing API/RBAC or AppRole facts, actual evidence dimensions, status and decision text to the same `contract`, `grouped_section`, `field`, `boundary` and `verification_panel` macros; their safe command/unavailable content remains provider-owned. Use neutral surfaces, consistent responsive label widths, horizontal dividers, Violet icons and natural wrapping without truncation. Preserve conditional remediation in Next Action and actual evidence ownership; no duplicate standalone action, colored evidence blocks, provider-specific layout forks or new CSS/JS. Do not infer provider execution from committed evidence.

**Canonical verification panel (#5387 follow-up; Kubernetes visual reference).** All capability detail providers use the same `verification_panel` macro: neutral full-width card, terminal icon, heading/helper and Copy action in the header, optional metadata/status strip, visible technical value in a bounded scrollable code viewport. No nested accordion, secondary colored cards or provider-local command renderer. Preserve each registered technical check, observed value/series, status, provider error and distinct registered query. Copy Script is reserved for actual operator commands; permission expressions, API requests and analytics queries use Copy. An unavailable command has no Copy action and no fabricated code. Existing provider authority and safe operator context remain unchanged. This standard applies to capability details, not unrelated technical-check disclosures.

Kubernetes, Metrics Source, Alertmanager, Runtime Observations, and Integration Runtime Overview use the same shared `View More` action from `_record_actions.html`. The action reuses `table_ui.action_classes()` with a quiet trailing `chevron-right`; `panel-top-open`, oversized `h-9` page-local buttons, and provider-specific action geometry are prohibited. Provider capability modals mirror the Kubernetes capability-evidence information architecture rather than inventing provider-specific card stacks: **Capability Contract → Validation Evidence → Operational Decision → Technical Verification → Evidence Boundary**. Provider-specific query/request syntax belongs only in Technical Verification.
- Shared Integration `View More` actions must preserve the optional `role` keyword so Runtime Observations, Capability Registry, Metrics Source, and Alertmanager can share one presentation macro without breaking semantic data markers.


- `Bindings & Consumers` tab badges count registered binding records, not only operational bindings. Source disconnects, failed runtime health, or failed binding validation must change binding status inside the workspace, not erase the registered-binding count.
- Kubernetes Runtime Decision `Primary Finding` must always resolve to one concise persisted-observation summary when attention factors exist; it must never render an empty finding because a presentation key is missing.


## Final Integration Audit Refinements — 2026-08-08

Before final lock, Integrations use the following canonical composition rules:

- **Configuration** — provider detail pages are read-only connection-contract workspaces. Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor expose registered identity, endpoint/transport evidence, authority boundary, operational flow, and a canonical `Configure Connection` action. Editing occurs on the dedicated `Edit <Provider> Connection` page; provider detail tabs MUST NOT embed editable forms.
- **Provider workspace tabs** — Metrics Source and Alertmanager use `integration_workspace_tabs.js` as the shared tab-state controller. Page-local copies of URL/hash synchronization, keyboard navigation, and `moveTab()` logic are prohibited.
- **Runtime Observation modal** — the content macro must call `_record_detail_modal.html` with `size='standard'`; it must not own a second standalone `<dialog>` shell. Diagnostic detail is shown once under `Diagnostic Review`; only a non-duplicative `standalone_message` may appear above it. Lifecycle and capability evidence remain optional dedicated boundaries.
- **Integration Runtime Overview** — runtime records use a full-width fixed-layout KAORI table and the shared native `View More` modal. Inline `View More / Hide Details` expansion is prohibited for runtime record detail.
- **Top-level connection registries** — Kubernetes, Metrics Source, and Alertmanager use responsive filter grids and full-width fixed-layout tables without forced desktop minimum widths (`min-w-[...]`) or registry-level horizontal scroll. Dense technical matrices remain the only horizontal-scroll exception.
- **Hero metrics** — provider Hero context metrics use `page_hero.context_metric()` instead of copied metric-card markup.
- **Style debt** — no new Integration verifier debt may be added. When an Integration file drops below its recorded debt ceiling, update the baseline in the same patch.

- Provider detail Hero posture is owned by `integrations/components/_provider_detail_posture.html` so the right-side posture card has identical geometry across Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor. Provider-specific text and evidence values may differ; card structure, metric density, and actions do not.

## Domain workspace visual and runtime feedback contract

**Provider Workspaces header action (Human UAT #6326):** all six Integration
domain workspaces use one `Provider Workspaces` launcher regardless of the
number of supported integration types. The shared
`integrations/components/_provider_workspace_actions.html` composes the
existing native Integration record dialog, canonical buttons, form field,
palette icon and empty-state primitives. Capability-labelled workspace rows
expose the existing read-first workspace and provider-selection registration
destinations; local search matches workspace and capability names without
provider requests. Preserve the existing conditional OpenBao workspace link;
its registration still uses the capability-owned provider chooser. The
shared domain partial owns the launcher/dialog within its HTMX replacement
boundary. Keep native focus/close behavior, responsive wrapping and light/dark
parity. No per-provider header buttons, duplicate registration flow, or
invented availability. Dialog row descriptions use concise, presentation-only
sentences (at most 50 characters for current workspace copy) with a one-line
desktop target and natural mobile wrapping; never truncate or replace the
underlying module descriptions. The portfolio Overview and provider-specific
registration/detail workspaces retain their own existing action contracts.


Orchestration, Observability, and Storage MUST use the same domain workspace shell and interaction hierarchy. The **Provider Registry** / **Bindings** tab rail is visually separated from the registry table surface; a table header must never appear as a continuation of the active tab strip. Provider and binding rows must preserve readable identity text when the application sidebar is open: prefer wrapping with bounded minimum table width and horizontal overflow over truncating operational identity or contract text.

Metrics is presented to operators through the canonical **Metrics Source** category. Product identity is shown from `provider_key` metadata (for example the currently registered provider labels), while route ownership, registry filtering, binding ownership, runtime keys, and shared workspace copy remain provider-neutral. A product label must never become a separate integration category or compatibility wrapper.

Loading feedback is operation-scoped. Full/Core Validation may animate only its validation loader; Runtime Refresh may animate only its runtime loader; capability registry filters/pagination may animate only the capability-registry loader; binding validation may animate only the binding loader. A parent validation job MUST NOT automatically activate nested registry loading bars.

**GitHub inventory interaction and detail (#5426).** Sync Repositories uses the existing canonical scoped inventory JobExecution and shared HTMX polling pattern. Read status by exact installation, job family and operation; do not reload the document or perform provider requests on GET. On terminal outcome, refresh the committed inventory decision, registry, unfiltered tab count and Hero grant count. Sync admission progress belongs to the Jobs/Activity Center; queued audit is not a session toast or persistent Deck item. HTMX admission rejection uses audited standard OOB feedback, while non-HTMX rejection retains redirect feedback. Terminal scoped JobExecution feedback uses the existing transient Operational Toast OOB renderer for the requester or notification subscriber (success, partial, failure, cancellation, expiry), with stable job-based identity and no duplicate audit write or queued redirect feedback. Do not render terminal inline callouts or emit toasts on normal detail GET. The committed job remains the result authority. Registry filtering and page size remain independent. Organization-scale revision collection (#5443) keeps grant discovery and retained exact-SHA coverage distinct: show committed All/Selected scope, current-granted count, eligible/observed revision count and missing exact SHA independently of table filters. Use the durable generation to rotate bounded 20-repository revision windows; no inline provider calls, schema change or new scheduler. Per-job deferred checks are not the same as retained missing evidence. Sync Repositories is the single explicit refresh action; remove the redundant Refresh Registry control and its dedicated route. Do not reinstate unconditional registry polling: job-scoped terminal updates refresh committed inventory while filters/page navigation also read persisted state. External or scheduled collection changes are reflected on the next page/registry read. The shared native View More dialog uses compact responsive fact grids, semantic access/state labels and a full, copyable SHA, preserving persisted repository identity, current effective grant, default branch and their separate observation timestamps, not inferred workflow/branch counts. Format observation time with user presentation preferences. Shared asset-owner confirmation retains provider-specific consequences and CSRF/guardrails while aligning the header, neutral scope explanation and destructive action.

**GitHub detail tab badge parity (#5396).** Runtime & History uses the existing GitHub Runtime Decision health projection (not a static job/delivery label or readiness status); full-page and Runtime Refresh HTMX responses use the same health label. Inventory & Lifecycle shows the unfiltered committed repository grant count as `1 Repository` / `N Repositories`, including known zero, and `Unknown` until a complete committed collection exists. Scoped inventory HTMX responses update the same framed badge; filtered matching totals never replace the committed count.

Validation and Runtime HTMX responses MUST refresh their framed-tab status badge out-of-band so newly persisted readiness/health labels are visible without a full page refresh. Provider-level labels remain derived from provider evidence; consumer-binding labels remain derived from binding evidence.

### Provider empty-state and registration consistency

- Provider front pages are already protected by `integrations.manage`; registry and coverage empty states MUST NOT repeat the same authorization decision inside the template. If the page is renderable, the canonical `Register Connection` action is renderable when no filters suppress it.
- Cross-provider consumer coverage uses the asset-centric term **Consumer Asset** and pagination uses **Assets**, not provider-specific `Scopes`.
- Registration workspaces share the same interaction hierarchy: Hero → `Connection Configuration` → `Connection Identity` → `Endpoint & Access` with operation-scoped `Test Connection` → compatibility/request controls → action bar.
- Registration Hero ownership is shared by `integrations/components/_provider_registration_hero.html`. Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor MUST NOT copy their own registration-posture panel. The shared right-side contract is `Registration Posture` / `Pre-save Requirements` / `Draft`, with `Before Save · Test Connection` and `After Save · Full Validation`, followed by `Back to Registry`. `Core Validation` remains an internal architecture term and is not operator-facing registration guidance.
- Registration naming uses **Register `<Provider>` Connection**. `Add Kubernetes Connection` and `Register Alertmanager Instance` are retired operator-facing labels.
- Registration/configuration right-context ownership is shared by `integrations/components/_provider_registration_context.html`. Provider connection forms render exactly two context surfaces: the provider flow and one `Related Operational Workspace` card. Do not restore separate expandable `Connection Identity & Contract`, `Compatibility Guide`, `After Registration`, or lifecycle cards beside the connection form; those details belong to Configuration, Validation & Capabilities, Runtime & History, or the provider's final lifecycle/source workspace after registration.
- The related workspace points to the provider domain (`Orchestration`, `Observability`, `Storage`, or `Registry`) and keeps the authority boundary concise. Any initial consumer binding created by a registration shortcut is described inside that related-workspace context instead of adding a third side card.
- `Test Connection` MUST be an HTMX operation with its own loading indicator and signed registration proof; it MUST NOT submit or refresh the entire registration workspace.
- Registration action bars use the shared gated-footer contract: `Connection Test Required` / `Complete Test Connection before registration.` before verification, then `Connection Verified` / `Verified connection payload is ready to register.` after verification, with `Cancel` + `Register Connection`. Metrics Source and Alertmanager MUST NOT omit Cancel or use `Instance` terminology in operator-facing actions.
- Registration identity fields use one wording contract: `Connection Name`, `Environment` when the provider persists environment context, and `Description`. Canonical placeholders are `<Provider> Production` and `Operational purpose and ownership context`. Endpoint placeholders use `https://<provider>.example.internal`; basic-auth usernames use `service-account`; secret fields use action wording such as `Enter password`, `Enter bearer token`, or `Enter secret key`.
- Keep field-level helper text sparse. Section headers own the explanation for Connection Identity, Endpoint & Access, compatibility, and operational controls. Per-field helper text is reserved for controls whose behavior cannot be expressed by label/placeholder alone (for example kubeconfig replacement behavior). Do not add explanatory mini-cards under ordinary registration fields.
- MinIO `Test Connection` proves S3 endpoint reachability, request signing, and the read-only discovery permission required by the provider. MinIO product identity and release compatibility are Core Validation evidence. Product identity may use MinIO deployment/server headers or the unauthenticated `/minio/health/live` probe so a reverse proxy that strips response headers does not create a false registration failure.
- Provider-specific fields may differ, but Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor must keep the same visual and interaction hierarchy.


### Asset-owner provider lifecycle

Kubernetes, MinIO, and Registry / Harbor are asset-owning provider surfaces. Harbor uses
the canonical provider-neutral `registry_instance` identity as its managed consumer asset;
its detailed artifact inventory remains owned by Artifact Registry. Their detail workspaces
use the same operator lifecycle model even though the technical evidence differs:

```text
Configuration
  → managed provider connection contract
  → Configure Connection
Validation / Capabilities
Runtime & History
  → operation-scoped Runtime Refresh
Inventory / Lifecycle
  → bound observability-source inventory
  → deletion guard
  → Delete Connection
```

Deleting an asset-owning provider removes only that provider identity, its managed
asset, and bindings that target the asset. Reusable cross-domain providers such as
Metrics Source and Alertmanager remain registered. Runtime observation and Activity Audit
history remain retained evidence. Active jobs referencing the provider or managed asset
block deletion.

Shared ownership:

- tab state and asset-owner destructive state are owned by `integration_workspace_tabs.js`;
- Kubernetes, MinIO, and Harbor destructive dialogs use `integrations/components/_asset_owner_delete_modal.html`;
- provider-specific templates supply only the asset label and deletion consequence;
- Kubernetes, MinIO, and Harbor use `Inventory & Lifecycle` as the fourth asset-owner workspace. It presents committed asset/inventory posture plus bound Metrics Source/Alertmanager sources as read-only operational evidence and owns the KAORI-side deletion lifecycle; source-binding mutation stays in Observability.
- Harbor's lifecycle workspace summarizes committed Registry collection counts/freshness and links to Artifact Registry for detailed Projects / Repositories / Artifacts. It must not duplicate Artifact Registry tables or issue request-time Harbor inventory calls.
- Deleting a Harbor registration removes KAORI-owned provider-derived Registry state and bindings targeting that `registry_instance`; it never deletes Harbor-native projects, repositories, artifacts, policies, users, or robot accounts.


### Asset-owner detail workspace parity

Kubernetes, MinIO, and Registry / Harbor are asset-owner provider surfaces. Their detail workspaces MUST share the same operational composition contract even when the provider-specific evidence differs:

- `Configuration` owns the persisted connection contract.
- `Validation & Capabilities` owns compatibility, provider capability readiness, an HTMX-filtered capability registry, and `5/10/25/50` pagination.
- `Runtime & History` owns operation-scoped runtime refresh plus the canonical shared runtime-history table with HTMX filters and pagination.
- the fourth asset-owner workspace is `Inventory & Lifecycle`. Kubernetes, MinIO, and Harbor render bound Metrics Source/Alertmanager sources through the shared asset-owner source table with HTMX pagination; this workspace is read-only for binding mutation and owns KAORI-side asset lifecycle actions such as governed deletion. Harbor additionally summarizes its committed provider-neutral Registry snapshot; detailed inventory remains owned by Artifact Registry without a provider-local product CTA.
- the fourth-domain header status MUST represent that domain's evidence plane. For asset-owner `Inventory & Lifecycle`, the badge reflects committed inventory state (for example `Committed Snapshot`, `No Committed Inventory`, collection-in-progress, or collection failure), never provider Full Validation readiness.
- asset-owner lifecycle action areas MUST NOT add provider-local job-management or product-navigation shortcuts. The canonical cross-workspace handoff is the read-only binding-owner action to `Open Observability`; lifecycle mutation remains the governed asset-owner action.

Provider-owned API identity MUST NOT be duplicated as a consumer binding. MinIO API ownership is represented by the MinIO/ObjectStorageSystem relationship; Kubernetes API ownership is represented by the Kubernetes connection/cluster relationship.

### Shared provider detail and observability coverage

- Metrics Source and Alertmanager Configuration tabs use `integrations/components/_provider_configuration_contract.html` and expose `Configure Connection`; edit forms live on dedicated edit routes.
- Edit connection pages for Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor keep exactly two right-context surfaces through `_provider_registration_context.html`: the provider flow and `Related Operational Workspace`. Validation matrices, RBAC explainers, runtime history, and binding diagnostics belong to their detail workspaces, not the edit form rail.
- **Provider edit-form parity.** Current provider edit pages reuse `integrations/components/_provider_edit_hero.html` for the Hero, `components/form_action_bar.html` with `embedded=true` for the in-card footer, and `components/action_button.html` for Cancel / Save actions. Provider-specific templates supply fields, API labels, Test Connection behavior, and copy only; they do not create provider-local edit Hero or footer geometry.
- User-visible edit guidance uses **Full Validation** for the post-save readiness gate. `Core Validation` may remain an internal architecture term but is not the operator-facing edit action label.
- **Observability binding mutation is source-owned.** Metrics Source owns metrics binding create/update/validate/remove actions; Alertmanager owns the equivalent alert-binding actions. Asset-owner workspaces never duplicate those mutation controls.
- Observability coverage is asset-centric, not Kubernetes-only. Metrics Source and Alertmanager coverage enumerates every managed asset registered in `consumer_assets.py`, currently `kubernetes_cluster`, `object_storage_system`, and `registry_instance`. Binding mutation is source-owned: operators create, validate, update, and remove Metrics Source bindings from Metrics Source and Alertmanager bindings from Alertmanager. Kubernetes/MinIO/Harbor asset-owner pages expose bound-source evidence read-only and link back to Observability.
- The `Bindings & Consumers` workspace on Metrics Source/Alertmanager uses one shared `Add Binding` modal. Asset type and asset identity are selected first; the Consumer Profile is resolved from the canonical asset registry plus the source provider's binding-profile registry. Provider-specific `Add Kubernetes Binding` or `Add MinIO Binding` forms are prohibited. The shared workflow uses the canonical responsive standard-detail width (`max-w-5xl`) so two-column preference/identity controls have adequate reading space without provider-specific width overrides.
- **Bindings & Consumers final-lock contract (2026-08-13, refined 2026-08-19).** Metrics Source and Alertmanager use the same summary-first registry contract. The always-visible row keeps only Consumer Binding, Binding Validation, Effective Resolution, and Actions. Provider identity, Consumer Profile, Resolver Preference, and binding-owned validation evidence are secondary details exposed through `View More` and expanded beneath the owning row. `Primary → Secondary → Fallback` is preference only; lower priority wins within the same role. Source Readiness, Binding Validation, and Effective Resolution remain independent states. New bindings and selector edits enter `Validation Required`; only successful Binding Validation grants binding eligibility.
- **Provider detail typography is shared across the entire Integration domain.** The hierarchy is fixed across Overview, Orchestration, Observability, Storage, registration forms, and provider detail tabs: **Primary workspace title** uses `text-base font-semibold text-content-primary`; its description uses `text-sm leading-6 text-content-secondary` with a bounded reading measure such as `max-w-3xl`. **Secondary section title** uses `text-sm font-semibold text-content-primary`; supporting section copy uses `text-xs leading-5 text-content-secondary`. **Evidence label / helper** uses `text-xs`; technical identifiers may add `font-mono` without changing hierarchy. Validation/Runtime must use the shared `connection_validation_header.html`, and page-local `text-xs` primary descriptions are prohibited.
- **Bindings & Consumers final-lock contract (2026-08-13).** Source Readiness, Binding Validation, and Effective Resolution remain independent states. New or edited bindings enter `Validation Required`; successful Binding Validation is required before resolver eligibility. The current registry presentation is summary-first with `View More` disclosure, not the retired seven-column compression layout.
- Consumer Binding Registry must prefer disclosure over compression. Do not force seven evidence dimensions into one horizontal row and do not shrink canonical controls to make them fit. Metrics Source and Alertmanager reuse `_binding_registry_layout.html`: the four-column summary is `30% / 18% / 18% / 34%`, reserving the widest region for canonical row actions. Secondary evidence expands below with three calm detail regions, and the table keeps a moderate `72rem` minimum width only as a constrained-viewport fallback. `View More` is a standard button in the Actions column—not inline Consumer Binding text—and validation result evidence is rendered inside the expanded row when present.
- Binding Validation progress uses the shared child `_validation_poller.html` contract. The workspace root must not poll and replace itself. The child poller replaces the complete scope workspace while a canonical job is active and disappears on a terminal snapshot, so persisted binding status and effective resolution refresh automatically when the worker completes.

- The shared Add Binding dialog explains the three-step workflow (`Consumer → Preference & Identity → Validation`) and the source-owned mutation boundary. Kubernetes, Object Storage / MinIO, and Registry / Harbor asset-owner workspaces remain read-only for binding mutation. Loading bars stay header-owned and binding registries use canonical `5/10/25/50` pagination.

- Future managed assets such as Vault extend the same flow by registering a canonical asset definition (for example `vault_system`) and compatible source profiles such as `vault-metrics-v1` and/or `vault-alerts-v1`. Once registered, the asset becomes eligible in Observability coverage and the shared Add Binding modal without a new product-specific Metrics Source/Alertmanager form or binding table.
- Metrics Source/Alertmanager Capability Registry tables use the same KAORI table hierarchy as domain Capability Registry: shared filter geometry, standard headers/cells, status inside the Status column, `View More` for detailed evidence, 5/10/25/50 pagination, and operation-scoped HTMX loading. Readiness labels must not float outside their canonical table/decision surface.
- Provider Configuration combines authority and lifecycle guidance into one `Operational Context` surface through `_provider_operational_context.html`; separate `Operational Boundary` and `Operational Flow` cards are retired.
- Provider readiness explanation uses `_readiness_explanation.html` and adapts content/style to Ready, Attention/Degraded, or Blocked/Failed while keeping the same geometry across Orchestration and Observability.

## Provider Detail Workspace Final Contract

Kubernetes, Metrics Source, Alertmanager, MinIO, and Harbor connection details share the same first three lifecycle domains:

1. **Configuration** — read-only `Connection Contract`; mutations happen in the dedicated edit workspace.
2. **Validation & Capabilities** — operator-facing lifecycle name. The action is **Run Full Validation**. Provider Core Validation may remain an internal architecture term, but provider detail UI must not expose `Core Validation` as the tab or workspace title.
3. **Runtime & History** — `Runtime Refresh` owns current reachability, latency, health, and diagnostics. It never substitutes for Full Validation.

The fourth domain is authority-specific: Kubernetes, MinIO, and Harbor use **Inventory & Lifecycle**; Metrics Source and Alertmanager use **Bindings & Consumers**.

Provider detail Hero posture evidence is sourced as **Produced by Full Validation**. Capability counts use **Validated Capabilities** consistently. Metrics Source, Alertmanager, MinIO, and Harbor runtime pages use the shared `integrations/components/_runtime_decision.html` decision surface; provider-specific technical evidence follows underneath. Kubernetes may retain additional lifecycle evidence, but its Runtime Decision semantics must remain equivalent.

**Runtime Decision Primary Finding contract.** Primary Finding is one short, state-first operational point: provider/runtime identity plus the current health, readiness, lifecycle, or named diagnostic requiring attention. It must not repeat full diagnostic prose and must not expose an Info Tip / hover disclosure. Detailed lifecycle, compatibility, capability, diagnostic, and remediation evidence stays in Runtime Evidence and Recent Runtime Observations. This rule applies equally to Kubernetes, Prometheus/Thanos through Metrics Source, Alertmanager, MinIO, Harbor, and future provider runtimes.

Bindings remain source-owned mutations. Asset-owner workspaces expose observability binding evidence read-only. Object Storage Inventory remains committed-snapshot owned and must not be recomputed by opening the MinIO integration detail page. Asset-owner fourth-domain status is inventory-owned, and provider-local job/product shortcuts are not part of the lifecycle action contract.


## Notification Channels

Notification Channels is the platform-wide outbound delivery integration at `/integrations/notification-channels`. It owns encrypted provider credentials, destination validation, provider adapters, retry/deduplication policy, and delivery journaling. Current providers are Telegram, SMTP email, and Microsoft Teams Workflows.

The page uses three canonical workspace tabs so provider setup, channel lifecycle, and runtime delivery evidence do not grow into one long configuration surface:

1. **Overview** — provider catalog, delivery contract, and ownership boundary.
2. **Channels** — configured channel registry plus add/edit configuration. The registry uses canonical `5/10/25/50` pagination with `5` as the default.
3. **Delivery Activity** — persisted `NotificationDelivery` evidence including channel/provider identity, event contract, domain/asset scope, severity, delivery status, attempt count, timestamp, provider message evidence, and sanitized failure evidence. The journal also uses canonical `5/10/25/50` pagination.

Consumer capabilities own event meaning and content. Current event contracts are `alert_intelligence.active_alert`, `report.generated`, and the Automation Control lifecycle events `automation.approval_required`, `automation.decision_approved`, `automation.decision_rejected`, `automation.execution_started`, `automation.execution_completed`, `automation.execution_failed`, and `automation.verification_failed`. Alert Intelligence remains responsible for enriched alert context; Reports remains responsible for report completion semantics; Automation Control owns governed decision/execution lifecycle semantics. Report schedules persist configured **channel identities**, not provider names or credentials. Automation Control does not own provider credentials or transport adapters.

Delivery domains and event contracts are source-controlled by `definitions/catalogs/notifications/outbound_delivery.yaml`. Forms and delivery services consume that catalog instead of maintaining duplicate hard-coded domain/event lists. Event metadata also owns whether minimum-severity policy applies, so future severity-scoped events do not require a new matching branch. Adding a future managed domain such as Block Storage therefore extends the catalog and producer contract without changing channel persistence or matching semantics.

Provider-specific form parsing, validation, edit-view projection, configuration partials, and transport delivery belong to the provider adapter contract. The workspace loops over provider definitions and includes each registered provider form partial; the core form service must not branch on Telegram, Email, Teams, or future provider names. New-channel creation has no implicit provider, domain, or allowed-event default: the operator explicitly chooses the transport and delivery policy.

A channel must be enabled, successfully tested, allowed for the requested event type, and scoped to the event domain before it is eligible for delivery. Provider choice changes transport only; it must not change the semantic meaning of the emitted event. Provider-specific transport presentation belongs to the provider adapter registry rather than the page service. The provider-neutral persistence model must not silently default a channel to one concrete provider. Automation decision-governance notifications are dispatched asynchronously after the decision transaction commits; transport failure may retry delivery but must never roll back or rewrite the approval outcome.

Hard deletion is lifecycle-guarded. A channel with persisted `NotificationDelivery` evidence cannot be deleted because cascade deletion would destroy delivery history; disable it instead. A channel referenced by any Report Schedule also cannot be deleted until the schedule removes that channel identity. The delete route must re-check the guard server-side and write Activity Log evidence when deletion is blocked.

## Observability metrics-source contract

The Observability domain owns one canonical `metrics_source` integration category. Each source stores product identity in `MetricsSource.provider_key`, backend implementation in `adapter_key`, and query contract in `query_language`. Registration, registry filtering, runtime evidence, binding ownership, and navigation use the Metrics Source category; current or future product labels are catalog data and never become canonical provider types or route families.

Metrics bindings may coexist for one managed asset when their query-horizon roles differ. Canonical routing fields are `Query Horizon` (`Recent Preferred`, `Historical Preferred`, `Balanced`) and `Routing Weight` (`1..100`). The resolver must never select solely by weight: eligibility/runtime health precede horizon routing, source role remains the failover tier, weight ranks candidates inside a horizon/role, and priority is the final operator-defined tie-break.

Metrics routing is horizon-aware and product-neutral. The configured `METRICS_RECENT_WINDOW_HOURS` boundary determines which horizon a time-aware query requests; each source advertises its default horizon through provider metadata and each binding owns its routing role/weight.


## Compact Domain Guidance

Contextual ownership, routing, and provider-boundary explanations that are useful during review but are not required operational state use the canonical `components/info_tip.html` pattern instead of permanent Violet guidance panels.

For Integration domain registries:

- every implemented Integration domain page uses one consolidated Info Tip beside the parent **Registry and Consumer Bindings** title, before the Provider Registry / Consumer Bindings tab row;
- the parent placement keeps guidance available regardless of the active tab and prevents filter/table headers from owning architecture guidance;
- Orchestration explains execution and control-plane authority;
- Observability explains Metrics Source / Alert Source routing authority;
- Storage explains native storage-state authority plus independent telemetry and alert sources;
- Registry explains provider-native Registry authority plus KAORI committed evidence ownership;
- keep the full explanation available on hover, keyboard focus, and touch through the shared Info Tip controller;
- do not reserve permanent vertical space for routing or authority helper copy;
- do not hide validation failures, readiness blockers, destructive warnings, or required workflow state in an Info Tip;
- domain-specific guidance remains provider-neutral where the owning boundary is provider-neutral;
- Integrations Overview is excluded because its portfolio and authority surfaces are first-class overview evidence rather than subordinate helper guidance.


### Hero context status ownership (#5410)

Integration provider registry, detail, edit, registration, domain and portfolio Hero status use the canonical `page_hero.context_status_badge` renderer, including provider detail HTMX OOB refresh. The Integration semantic status adapter remains the table/registry status authority; `integration_hero_status` maps its existing tone vocabulary to the Hero badge only. Portfolio status is Ready only when a nonempty committed portfolio is completely ready; configuration alone is not readiness. Keep existing provider-specific registration, validation, configuration and Back to Registry actions, and the existing OOB target IDs. No change to provider readiness or mutation authority.


**Ansible provider detail visual parity (#5427).** The canonical provider-detail Hero uses a compact committed Git source-state helper; full source diagnostics remain in Validation & Capabilities. Execution remains independently blocked regardless of the Git source check. The Hero transitions directly into the shared four-tab framed connection workspace, matching the post-Hero rule (#4835/#4839). The exact-connection Open Infrastructure Automation link belongs to the Inventory & Lifecycle section header and is shown only with the destination permission. Configuration retains the shared provider configuration contract and operational context macros, with compact evidence helpers and complete immutable values; no local alternate design or additional action strip.


**Ansible immutable configuration (#5431, #6330).** The shared Configuration Contract renders full immutable source identifiers with responsive monospace wrapping. Authorized Configure Connection opens the full-page shared connection form. #5448/#5449 allows a validated update for unused source-only records; dependent records stay read-only with a replacement path. No transfer of old operational evidence. Source-only validation requires no Kubernetes RBAC, GitHub credentials or SSH credentials; worker, inventory, SSH, credentials and approval belong to the governed Infrastructure Automation workspace. No redundant setup-reference modal.


**Setup Reference visual parity (#5434, #6330).** The Kubernetes RBAC reference is the canonical visual reference: compact shared summary, standard native dialog, integrated workspace tabs (when multiple distinct policy/configuration examples exist), one selected example with scope facts, copy action, bounded code viewport and concise provider-owned boundary. Do not use a setup modal for source evidence, plain-text workflow instructions or duplicate prerequisites.


**Configuration badge and immutable evidence parity (#5438, #6330).** Ansible's Configuration tab uses the connection environment, consistent with Kubernetes, Harbor and Metrics Source. Complete immutable Git commit/tree and execution image references remain directly readable and selectable in Configuration with responsive wrapping; no dependence on a setup-guide dialog. Other provider defaults remain unchanged.

**Ansible Configuration content parity (#4834).** Kubernetes Connection Contract is the reference for common identity and environment copy, canonical description, Connection Evidence, authority boundary, lifecycle step phrasing and footer. Ansible uses the same shared layout and concise wording for equivalent concepts, while source revision, toolchain, execution environment and independent admission remain provider-specific. Lifecycle stages describe the controlled workflow, not current completion. Do not introduce Kubernetes API readiness claims or a redundant setup-reference modal.

**Provider configuration revision parity (#5446/#5449).** Configure Connection follows the same full-page Add/Edit navigation and shared form/context rail as other Integration providers. Eligible Ansible source-only connections use the shared Edit Hero, Validate Source and Save Changes with exact current policy and a connection/state-bound proof. Dependent connections retain immutable-source posture and a separate replacement path. Both methods use existing destination permission; no automatic operational evidence or binding transfer.

**Minimum-access setup reference standard (#6330).** Setup references are
conditional, not a required section for every integration. Render one only
when an administrator must prepare a concrete external permission, access
policy, role or provider configuration to use an integration capability.
Use Kubernetes RBAC as the canonical visual reference. The six existing
reference providers (Kubernetes, Metrics Source, Harbor, MinIO, GitHub,
Vault) use the shared setup-specific summary, standard native dialog,
integrated workspace navigation and example macros. For multiple distinct
examples, use shared Flat Modal Tabs (`workspace_tabs.render(..., modal=true)`):
content-width square controls, neutral background, Violet active text and
bottom underline; no rounded top corners or filled selected surface.
A single example does not require tabs. Each example contains a concise
purpose, baseline/optional scope and access facts, a copyable provider
policy/configuration or exact permission specification, and an access
boundary when applicable. Preserve provider-owned policy semantics and
literal example bytes. Code surfaces are for technical artifacts, never
general workflow prose. Do not duplicate persisted evidence, validation
results or operational steps. No guide creates a grant or attests execution
readiness. Ansible source-only Configuration has no setup modal; remote
access prerequisites are governed at the relevant operational step.
Other record-detail dialogs and page-level tab styles remain unchanged.
Validate all six guides in desktop/mobile, light/dark and keyboard UAT.

**Ansible Configuration evidence width (#4834).** The four evidence cells use the shared contract's opt-in balanced desktop grid to allocate more width to immutable Git commit/tree identifiers; full SHA values remain rendered and selectable, with natural wrapping when necessary. Shorten Ansible authority and lifecycle helper sentences at source, not through CSS truncation. Other provider layouts and copy remain unchanged. Visual acceptance requires both sidebar states.

**Ansible Validation & Capabilities parity (#4842).** Reuse the canonical connection validation header, provider capability readiness, readiness explanation, shared evidence fields, capability registry table, View More native dialog and server-filtered pagination (5/10/25/50). The primary action is Run Full Validation, scoped to the complete registered Git source contract: the existing CSRF-protected Git-only action commits source evidence and returns to Validation. The capability registry reads the source-only eligibility projection, never infers execution readiness; search/pagination use the same permission-protected detail endpoint and return only the registry for HTMX. Review and governance gate tables retain their independently computed 8+2 counts, Plan currentness and approved review-only dispatch. Runtime/SSH/Kubernetes mutation stays independently governed by Infrastructure Automation. No hidden execution action or live provider request on GET.

**Ansible validation content navigation (#4842).** Retain the four main
Integration domains and use shared Tab Style 4 Content Tabs inside Validation
with independent URL key `validation_view` (Capabilities, Preflight & Plan,
Compatibility). Preserve the existing local workspace controller, keyboard
navigation, browser history restoration and registry HTMX search/pagination.
The conditional attention panel follows Kubernetes validation; source
verification evidence belongs to the Source Validation capability detail,
not an additional overview card. The registry includes the actual committed
source status and review-only qualification from canonical preflight,
compatibility and Plan-currentness projections. It never grants execution.
Preflight displays the fixed 8+2 gates in a paginated shared table and a separate
review-only Plan action section. Compatibility displays target candidate,
registered release, policy and operation qualification. Do not manufacture
permission or ready states for unimplemented operation admission. This is
provider validation and review, not an execution workspace.

**Ansible validation Access parity (#4842).** The primary detail frame uses
Framed Workspace Tabs; its secondary validation views use shared Content Tabs
server navigation with independent `validation_view` and HTMX workspace
selection. Run Full Validation uses the existing CSRF-protected POST,
shared loading bar, disabled submit and operational-feedback OOB response.
Replace only the Validation workspace; update the committed source badge,
Hero and Configuration through scoped OOB fragments. Preserve the primary tab
controller and active validation view, filters and pagination. Plain POST
retains the existing redirect fallback. Shorten or expand marked helper copy
within its available space; no CSS clipping or permanent SHA abbreviation.

**Ansible qualification registry parity (#4842).** Capabilities, Preflight &
Plan, and Compatibility use the canonical table/filter/loading/pagination
and View More native record-detail dialog contracts. Preflight retains the
8 review + 2 governance gate counts and separately governed review-only Plan
action. Compatibility exposes target, release, API support and policy in
operation detail dialogs. Status and evidence are read from committed
projections; no execution authority is inferred. Default page size is five.


**Ansible validation registry header parity (#4842, #2317).** The source-only
action uses Run Full Validation, the shared validation-header loading
bar, and request-scoped Activity Center progress. Full refers to the complete registered source contract, never worker admission. Capabilities,
Preflight & Plan, and Compatibility use the shared table block header,
one title-adjacent Guide, header-owned loading indicator and conditional
Clear Filters immediately before right-side status or metadata. The filter
row contains the search field; header actions are refreshed with each owning
registry HTMX response. Gate counts remain in readiness and the tab badge.
Do not repeat execution boundaries in registry footers; the readiness
decision, title Guide and per-record evidence retain them. Preserve the
independent Review-Only Plan section and its existing authorization checks.

**Ansible validation surface consolidation (#4842).** The primary detail
frame and full validation workspace own their visible surfaces; secondary
server-tab content remains an unframed HTMX boundary. The full validation
section uses the same shell and body padding as Kubernetes. The
shared readiness summary contains a concise gate-specific prerequisite and
next action, without a duplicate explanation card or repeated gate badges.
Full reasons remain in the committed registry evidence. Review-Only Plan is
a separate compact section inside the primary Validation tab, immediately
above the full validation workspace, matching Kubernetes Capsule RBAC
Bootstrap placement and spacing. It retains committed status/currentness,
guarded submit and disabled reason. Its OOB innerHTML refresh follows source
validation and secondary-tab navigation without replacing the tab controller. Its operation does not grant execution or replace Infrastructure
Automation ownership. No global component geometry is changed.

The synchronous source validation request uses the shared request-submit
running state and header loading bar; it does not fabricate a worker job or
poller. The spinner and Validation Running label reset on completion or
transport failure. Secondary Content Tabs retain real URL/HTMX navigation.

**Provider validation presentation parity (#6353).** Connection-detail validation
uses `action_button.validation_submit` (Run Full Validation / Validation Running)
with the Kubernetes Violet running treatment and canonical header loading bar.
Provider scope remains explicit in the title, description and Guide. Real
worker state owns polling and task identity; Ansible uses the same status strip
with request-owned progress, no invented task ID. OpenBao retains its existing
native observation flow. Registration checks and binding/runtime actions remain
separate operations. Review-Only Plan uses an independent compact operational section with the
Capsule RBAC Bootstrap disclosure pattern. Show committed status, connection,
blocked reason and guarded action in the header; the collapsed summary shows
review coverage and generation eligibility, with three-column evidence and
currentness details on demand. Match the Kubernetes reference five-unit gap
between the compact operational card and Full Validation. No execution policy is changed.

Ansible's first Review-Only Plan card uses only the primary tab content padding; no additional top margin is added. The five-unit gap applies only between the Plan and Full Validation. Compact Plan generation copy remains gate-specific without truncation.
