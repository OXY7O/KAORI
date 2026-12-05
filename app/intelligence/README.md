# Intelligence domain

Intelligence is KAORI's central rule, recommendation, alert-enrichment, and
immutable decision domain. Analytics workspaces consume this domain instead of
maintaining duplicate page-specific recommendation logic.

## Responsibilities

- `catalog.py`: canonical rule definitions and P1-P4 severity semantics.
- `recommendation_engine.py`: rule evaluation and recommendation construction.
- `service.py`: public use cases, filtering, and recommendation orchestration.
- `workflow.py`: immutable decision approval and rejection transitions.
- `routes.py`: read-only domain-owned HTTP/HTMX surfaces for Recommendations and Rule Catalog.
- `../alert_intelligence/`: multi-domain active-alert normalization, scoped recommendation context, and provider-authority presentation.
- `../notification_channels/`: platform-wide outbound delivery integration consumed by Alert Intelligence, Reports, and future governed capabilities.
- `../alert_delivery/`: Alert Intelligence background dispatch orchestration over configured Notification Channels.

Rules must identify source, domain, impacted assets, evidence, and remediation.
Imported and internal rules share one catalog contract. Do not embed page-specific
recommendation rules directly in analytics routes or templates.

Cross-domain domain/Intelligence ownership is governed by
`docs/architecture/domain-intelligence-ownership-standard.md`. Operational domains own
facts, lifecycle, analytics, forecasts, anomalies, and committed evidence; Intelligence
owns recommendation semantics, Rule Catalog, Accepted Risk, Alert Intelligence escalation,
and decision state. Automation Control remains the governed execution bridge.

## Cross-domain automation orchestration

The **Automation Control Center** is intentionally owned by the application layer
under `app/intelligence/automation_control/`, not by this domain. It coordinates read models
and governed commands across Knowledge, Intelligence, Resolver, and Production
Readiness without making those domains import one another. The application layer
may call Intelligence public use cases; Intelligence must not import the
Automation Control package.

Route: `/intelligence/automation-control`

See `docs/architecture/domain-20-automation-control-center-ui.md`.

## KAORI Violet presentation standard

All Intelligence workspaces use the KAORI Violet Infrastructure design system.
Intelligence Overview, Recommendations, Catalog, Alert Intelligence, and the cross-domain Automation
Control Center share a solid violet hero, a right-side posture card, tokenized
surfaces and borders, `rounded-xl` sections, `rounded-lg` internal object blocks,
violet focus states, and compact rectangular status/metadata labels. Semantic
green, amber, red, cyan, and slate remain reserved for operational state,
priority, or risk; decorative blue gradients and literal slate surfaces must not
be reintroduced.

## Intelligence Workspace Presentation

The category root `/intelligence/` renders **Intelligence Overview**. The landing page is intentionally provider-free: it summarizes committed findings, registered asset coverage, Rule Catalog posture, and Automation Control governance state, while live provider alert retrieval remains owned by Alert Intelligence.

Intelligence Overview, Recommendations, Rule Catalog, Alert Intelligence, and Automation Control use the canonical Intelligence workspace contract documented in `docs/design/components/INTELLIGENCE_WORKSPACE_STANDARD.md`.

**Intelligence Overview Visual UAT — #4791 (2026-11-15):** The
`Intelligence Summary` retains its four source-qualified KPI readings and
semantic posture status, and now shows a neutral `4 Indicators` metadata
label beside the section title. Use shared `section_intro.render` immediately
above `Intelligence Posture` (Intelligence Assessment) and
`Intelligence Workspaces` (Workspace Navigation), preserving the original
owning card titles and short descriptions. Both cards expose the shared
`info_tip.render(variant='guide')` in their title row. These Guides explain
committed Inventory freshness limitations, Alert Intelligence/Rule Catalog/
Recommendations/Automation Control ownership, read-only Overview semantics
and worker-owned provider collection. The former standalone
`Operational Boundary` card below the workspace list is removed because it
repeated the Guide information. The shared Intelligence workspace macros
accept optional `title_extra` content; existing status labels and callers
are unchanged. No provider read, approval, or automation action is added.


Automation Control is the governed bridge from Intelligence evidence to controlled execution. Its UI exposes factual **Governance Only** state across Overview, Runbooks & Bindings, Decision Review, Execution Control, and Production Readiness whenever infrastructure execution is disabled. Runbooks now use a source-controlled **System Runbook Catalog**: operators activate validated immutable contracts and configure environment-specific bindings instead of authoring action JSON manually. Catalog activation validates adapters shipped by the build without requiring `RESOLVER_ENABLED_ACTIONS`, so Governance Only preparation does not open the runtime execution registry. Custom authoring remains locked behind `CUSTOM_RUNBOOK_AUTHORING_ENABLED=false` until simulation, maturity, regression, and security contracts are production-ready. Deployment policy, safety controls, readiness evidence, and rollout stages remain writable without opening the resolver boundary. Active alert evidence is independently materialized into deduplicated candidates; accountable review uses immutable decisions and maker-checker approval where required. Infrastructure execution is default-deny behind `AUTOMATION_EXECUTION_ENABLED=false` and is revalidated at authorization, application admission, and worker admission. The Kubernetes Deployment restart pilot uses one-time authorization, canonical jobs, server-side dry-run, rollout-health verification, recovery evidence, lifecycle notifications, audit evidence, and immutable dead letters that require fresh evidence for another attempt.

**Intelligence Posture neutral metric-row visual refinement (#4791, 2026-11-15):**
The three linked posture signals share one existing `Intelligence Posture`
surface and use a responsive neutral divider-based metric row, consistent
with the existing `Intelligence Summary` KPIs. There are no colored card
fills, individually outlined cards or semantic-colored borders. A small
source-derived icon plus explicit title preserve operational state; aligned
headers, a minimum two-line value region and concise copy maintain a common
supporting-text baseline across the three desktop columns. Mobile uses
stacked rows and subtle separators. Evidence Freshness supporting text is
shortened to `24h committed Inventory only.`; the title-level Guide keeps
the independent security, metrics and analytics qualification explicit.
Critical counts, external collection ownership, governed execution state
and alert/automation failure semantics remain source-derived and unchanged.

## Intelligence baseline lock v1

The current Intelligence surface is **baseline-locked**, not declared feature-complete.
The lock protects the implemented evidence/read paths and the fail-closed boundary for
capabilities that are still being built. It must not be interpreted as approval to enable
reserved mutations or unfinished provider paths.

Locked current-state contracts:

- **Recommendations** is an active, read-only, multi-domain evidence review surface backed by the
  central Intelligence evaluator. Kubernetes findings remain cluster-scoped for Kubernetes consumers;
  Object Storage findings are evaluated from committed provider-neutral inventory, with MinIO as the
  first validated Object Storage provider. Current forecast recommendations also consume current worker-materialized Object Storage forecast snapshots.
- **Rule Catalog** exposes canonical definitions. Rules that do not yet have a validated
  provider/evaluator path remain **Reserved Plan**.
- **Alert Intelligence** supports committed recommendation-origin AlertCase browsing for Kubernetes, Object Storage, and **Artifact Registry** (selected enabled/active Registry IntegrationInstance only). Unknown, disabled, or blocked Registry scopes fail closed rather than widening into another domain or all assets. Registry AlertCase browsing is not the same as Registry provider-native alert collection: Alertmanager-first/Metrics Source fallback materialization into Registry Analytics remains a separate workstream (#952). Kubernetes/Object Storage provider alert-source selection continues to prefer Alertmanager with bounded Metrics Source fallback. Committed Recommendations and Rule Catalog definitions provide contextual enrichment without asserting causal correlation. **Registry notification routing is available only through a dedicated, explicitly configured AlertRoutingPolicy with a validated Registry-scoped channel**. The previous implicit default/broadcast path stays disabled, and blocked/disabled/foreign Registry IntegrationInstances are refused. Dev Container UAT and human security acceptance remain pending; this is not official admission. A global Alert Intelligence Summary remains visible while one tabbed workspace uses the shared KAORI Content Tabs (server-owned link mode) for Alert Records, Correlation & Guidance, Notification Delivery, and Evidence & Ownership. Tabs appear before a compact shared Operational Context (domain/asset/source), while Alert Records owns its own auto-refreshing search/severity/state filters and Reset Filters action with no Apply button. Active section content stays inside the same workspace surface. Server and HCI enrichment remain **Reserved Plan**.
- **Notification Channels** is owned by Integrations, not Intelligence. Alert Intelligence consumes the platform delivery contract while Alertmanager remains the raw alert routing/receiver authority. Recommendation dispatch and replay consult the Intelligence-owned routing admission callback registered by the application factory before Celery initialization. Missing registration denies recommendation delivery; other event families retain their independent policy boundaries. The transport layer does not import Intelligence execution modules.
- **Automation Control** is an application-layer orchestration surface. Validated System Runbook activation, deterministic environment bindings, candidate review, decision approval/rejection, deployment-policy configuration, safety controls, readiness evidence, and ordered rollout configuration are governance operations and remain available while infrastructure execution is disabled. Custom runbook authoring is intentionally not production-supported yet. The resolver boundary is independently fail-closed behind `AUTOMATION_EXECUTION_ENABLED=false`; authorization and the worker both enforce it. Execution/verification lifecycle events and decision-governance events are delivered asynchronously through the Integrations-owned Notification Channels contract. Dead-letter executions are immutable and are never replayed with consumed one-time authorization; a retry requires fresh evidence and a new candidate/decision lifecycle.

Deferred work is allowed to evolve behind those boundaries. A future feature-complete
review must add the applicable Functional, Integration, Security, Rendering, and E2E
evidence before reserved capabilities are promoted to Available or mutation execution is
enabled.


## Rule Exception / Accepted Risk governance

Rule Catalog owns time-bounded Accepted Risk governance for active recommendation findings. An exception records a canonical rule, asset scope, reason, risk/change reference, owner, expiry, and revocation evidence. It never changes the underlying recommendation truth: a non-compliant finding remains visible and searchable while AlertCase promotion is suppressed only for the active exception window.

Two scopes are supported:

- `rule_asset`: covers all current and future active findings for the same canonical rule and asset until expiry. This is the preferred scope for one shared constraint, such as many unencrypted buckets on the same Object Storage system.
- `finding_keys`: covers only explicitly selected active finding identities on one asset, allowing partial acceptance while uncovered findings remain actionable.

Overlapping active exception scopes are rejected so one finding cannot have ambiguous accepted-risk ownership. Expiry is mandatory, permanent exceptions are intentionally unsupported, and revocation releases covered findings back to normal alert eligibility on the next reconciliation cycle.

Alert Intelligence consumes this governance state; it does not redefine it. Recommendation evidence remains child-granular, while alert promotion may use the Rule Catalog grouping policy. `rule_asset` grouping creates one AlertCase per canonical rule and asset, preserves each child recommendation in `recommendation_sources`, derives severity from the highest active child, and shrinks or closes the case as individual findings clear or become covered by Accepted Risk. Existing finding-level cases are closed as `superseded` when a grouping policy change rehomes their active findings into the new grouped identity; this disposition does not claim source recovery.

## Object Storage recommendation ownership

Object Storage recommendations reuse the central Intelligence catalog and finding lifecycle; they do
not introduce a MinIO-specific Intelligence workspace. Current active MinIO-backed evaluators consume
only committed `ObjectStorageSystem` / `ObjectStorageBucket` evidence for bucket quota pressure, public
exposure review, and missing encryption configuration. The recommendation evaluator does not issue live
MinIO, Metrics Source, or Alertmanager queries. Provider identity is attached to each finding as evidence while the
canonical rule domain remains `object_storage`.

Reusable recommendation callers must scope findings with canonical `domain` + `asset_key`. Kubernetes
Dashboard explicitly requests `domain='kubernetes'`, preventing Object Storage findings from leaking
into a Kubernetes-only surface. Object Storage Analytics recommendation tabs consume the same Intelligence finding source rather than
re-implementing these rule conditions.

## Dashboard recommendation action copy

The canonical Intelligence rule catalog may declare an optional `dashboard_action` alongside
its complete `recommended_action`. This is **authored operational microcopy per rule**,
not a character-trim, generic action mapping, or a new recommendation evaluator.
Object Storage and Artifact Registry dashboards display `dashboard_action` when defined,
falling back to the complete action for unmapped or older findings. Kubernetes retains
its existing action descriptions.

Write short, specific steps that retain provider/source authority, approval requirements,
evidence refresh, and necessary conditional wording. Do not turn a conditional policy
recommendation into an unconditional mutation instruction. The full `recommended_action`,
impact, detailed evidence and remediation remain owned by Intelligence and available
through the existing linked Recommendations detail. Shared dashboard card geometry and
status/priority/ranking/asset scopes stay unchanged.

## Object Storage Rule Catalog coverage

Rule Catalog now records Object Storage definitions as canonical `object_storage.*` rules with explicit
provider coverage. MinIO is the currently validated provider coverage for Object Storage inventory,
forecast, and metric-signal definitions; the provider name is evidence metadata rather than a separate
rule namespace. Metric-signal catalog entries mirror the current Object Storage Analytics capacity,
request-error, waiting-request, and offline-node boundaries. The catalog schema uses a generic
`evidence_boundary` field so Metrics Source, Alertmanager, provider APIs, committed inventory, and worker
artifacts can coexist without making one backend the Intelligence schema owner.

### Per-channel resolved delivery and policy authority (#1512)

Firing/resolved delivery evaluates only candidate durable recommendation AlertCases in keyset batches. Closed cases lacking successful prior firing delivery do not qualify for resolved dispatch, even if their per-case completion marker is unset. The resolved completion marker is committed only once every eligible destination from successful prior firing evidence has a successful resolved delivery. A failed channel remains retryable by the same idempotent channel/event key without re-delivering to channels already sent. Previously stranded failed rows can re-enter candidate selection; historical successful resolved cases remain out of the normal dispatch scan.

Channel defaults are permitted only when **no explicit governed routing policy covers the case domain**. A configured but nonmatching/disabled policy must not trigger a broader default broadcast. Registry AlertCase delivery is policy-only: no domain-default fallback, no cross-domain policies, and no delivery from invalid/disabled/blocked Registry providers. Delivery requires a current, validated Registry-scoped channel. Local UAT and human acceptance remain pending. The delivery ledger remains authoritative for retry success and channel suppression; no webhook listener is introduced.

## Alert Intelligence notification delivery

Notification Channels is an Integrations-owned provider-neutral outbound delivery layer. Telegram, SMTP email, and Microsoft Teams Workflows are the current adapters. Channel credentials are stored through `EncryptedText`; the generic persistence contract stores encrypted provider credential payload, destination, provider configuration, severity policy, and domain scope without Telegram-specific database columns.

Automatic Alert Intelligence notification polling runs on the existing maintenance worker queue. Current environment controls are:

- `KAORI_PUBLIC_BASE_URL` (canonical absolute KAORI URL used in notification links)
- `ALERT_INTELLIGENCE_NOTIFICATION_ENABLED` (default `true`)
- `ALERT_INTELLIGENCE_NOTIFICATION_INTERVAL_MINUTES` (default `1`, bounded `1..60`)
- `NOTIFICATION_DELIVERY_TIMEOUT_SECONDS` (default `10`, bounded `1..60`)
- `NOTIFICATION_DELIVERY_MAX_ATTEMPTS` (default `3`, bounded `1..10`)

An enabled channel is not eligible for automatic delivery until Test Delivery succeeds. Active-alert events are deduplicated per channel and alert episode; failed deliveries can retry up to the configured attempt ceiling. Alertmanager remains the authoritative raw routing/receiver layer. Alert Intelligence emits enriched alert events into Notification Channels; Scheduled Reports can use the same channel infrastructure for report completion events.

### Rule Catalog detail bounded read model (#1523)

Definition listing remains source-controlled and read-only. Opening one exception-enabled rule evaluates only its canonical rule/domain, and Tenant Governance evaluation is skipped for unrelated Kubernetes rule families. Exception history is limited to 12 newest rows in SQL; active/expiring totals use scoped SQL aggregates and only current finding assets require active-row hydration. Owner options are read only for authorized create workflows. Partial evaluator evidence must be disclosed, not silently represented as recovered or eligible for Accepted Risk creation. This path performs no live infrastructure-provider requests.

## Vault source-qualified provider AlertCase correlation (#2807)

Central Alert Intelligence owns the **internal-only candidate plan** for a
Vault `provider_alert` AlertCase sourced from committed Alertmanager
observations. This is a read-only correlation contract, not case
creation/resolution. See `app/intelligence/alert_intelligence/vault_provider_plan.py`
and `app/secrets_pki/TELEMETRY_BINDING.md`.

The case key is scoped opaque HMAC source/occurrence identity; no provider
alert name/path, raw fingerprint, arbitrary labels or annotations are used
to join. Prior cases must have exact provider/source identity, minimal
allowlisted provenance, and `routing_state=suppressed`; ambiguous, legacy,
sensitive or cross-domain matches block rather than merging. Case absence
in a recent but bounded source response **never** proves recovery.
The existing Alert Intelligence user-facing workspace remains explicitly
recommendation-scoped; no provider-origin cases are projected to it.
Activation requires separate #724 authorization, governed policy, source
recovery validation and real DevContainer/human UAT.

## Internal Vault provider AlertCase admission (#2813)

The internal writer `app/intelligence/alert_intelligence/vault_provider_admission.py`
reuses **canonical** `AlertCase`, `AlertCaseEvent` and `AuditEvent`,
rather than introducing a separate case system. It is **not called by any
route, scheduled task or worker** and requires explicit
`KAORI_VAULT_PROVIDER_CASE_ADMISSION_ENABLED=true` opt-in at runtime,
an active operator identity with both Intelligence decision/view and
Secrets & PKI sync/view permissions, and a fresh exact Vault source.
With the flag absent, it returns disabled and does not write cases.

On PostgreSQL, same-source work is serialized by row locks on the binding
and `AlertSignalSnapshot`; the candidate plan is recomputed inside the
transaction. Only at most ten new firing cases can be inserted per call;
previously admitted exact firing cases may be refreshed once per new source
generation. Every case is routing-suppressed and has a generic name,
opaque handle, canonical scope IDs and allowlisted provenance only.
Other source states, old closed cases, failures and missing occurrences
are never resolved, closed or reopened. Writes append sanitized case
timeline and audit entries, with no notification delivery.

**This is not provider-case feature activation.** Alert Intelligence
workspace visibility, case mutation routes, scoped RBAC for per-source
access, routing policy and recovery/closure semantics are still gated
workstreams, and must be authorized and UAT-proven before this internal
entrypoint is connected to an operator action.

## HV-12 instance-scoped read-only provider AlertCase workspace (#2817)

Central Alert Intelligence has a **separate read-only Vault Provider Cases**
view that reuses the existing Violet Hero/table/blocked-state components.
The existing recommendation-only workspace and mutation endpoints remain
unchanged for recommendation cases. Generic AlertCase mutation operations
explicitly refuse `secrets_pki/provider_alert` case IDs, even when guessed.

The scoped Vault view requires **both** `intelligence.view` and
`secrets_pki.view` in an active normalized KAORI role, plus an **approved
active exact-instance `ScopeAccessPolicy` revision** for the same actor,
Vault integration ID and `secrets_pki.view`. Neither a super-admin role
shortcut, a mount-only grant, ownership nor a related source implies the
instance case grant. More than one approved matching instance grant is
ambiguous and denies. Revoked, expired, pending, foreign, unavailable or
inactive-instance policies deny without existence disclosure.

Only an explicitly supplied canonical Vault instance ID can be viewed.
The server locks the existing scope policy/revision, reads qualifying
case records, and commits generic Activity Audit evidence in the same
transaction before rendering. Audit persistence failure denies case access. Audit failure denies the read. The query is capped at 100 records,
uses existing pagination default five, and rejects any unqualified case
rather than silently showing a partial trusted population. Case details
re-evaluate the policy and exact asset before revealing safe, generic
committed fields. No fleet fallback or Secret path/fingerprint/labels/
annotations/HMAC-key/provenance material appears in the HTML.

**No provider-origin AlertCase lifecycle writes, routing, notification
activation, direct provider GET or Secret inventory read is added.**
The opt-in admission contract #2813 remains disconnected from HTTP and
workers. Source failure or absence is not resolved/healthy evidence.
Human Visual QA and scoped Postgres/DevContainer UAT are still required.
Focused tests: `tests/intelligence/test_vault_provider_case_workspace.py`.


### HV-12 exact-instance write scope and recovery projection hardening (#2821)

The opt-in internal `admit_vault_provider_cases` writer requires the existing
#724 **exact approved instance-level** `ScopeAccessPolicy` in addition to
all four capabilities in an active normalized role:
`intelligence.decisions.create`, `intelligence.view`,
`secrets_pki.sync`, `secrets_pki.view`. The approved `secrets_pki.view`
scope constrains the specific Vault instance; it does **not** imply the
additional global sync/decision capabilities. Roleless Super Admin and
mount-only grants cannot bypass the resource-scope gate. The grant is checked
while the same source binding remains transaction-locked; any denied,
unavailable, expired or ambiguous policy fails closed before case writes.

Vault provider cases created by this contract have source state `firing`.
The read-only scoped workspace rejects rows claiming `resolved`, since
HV-12 has no source-qualified recovery/closure transition. Missing
observations remain unknown, never resolved. Real PostgreSQL race tests
and operator/denied-scope UAT remain mandatory and Not Tested.
