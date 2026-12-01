# KAORI Hero Component Standard v1.9

This document is the authoritative implementation and semantic contract for authenticated KAORI page heroes.

Canonical implementation:

```text
app/templates/components/page_hero.html
```

Canonical enforcement:

```text
scripts/verify_hero_component_standard.py
tests/contracts/design/test_hero_component_standard_contract.py
```

The v1.9 change preserves the accepted Violet identity, dark-mode ownership, accessibility, HTMX stability, context semantics, responsive Hero grammar, and v1.8 phone-native compact composition while making **non-redundant eyebrow/title identity** an explicit KAORI-wide semantic contract. The phone contract removes desktop minimum-height floors, reduces padding/gaps and typography, omits the decorative leading icon, and prioritizes primary metadata/context evidence. From `sm` upward, the established v1.7 geometry and typography remain authoritative. UAT clarification under #470 makes the description intent executable: 7–15 words, preferably 8–12 words, one action-oriented sentence, maximum 68 characters, and **one visual line at canonical non-phone widths (768 px and above)** without ellipsis, clipping, or hidden overflow. Phone viewports below 640 px may wrap naturally for readability.

## Purpose

A Hero answers, in order:

1. Where am I?
2. What page or object is this?
3. What is the page used for?
4. What scope, evidence boundary, readiness, or posture applies?
5. What is the primary next action?

Required hierarchy:

```text
Identity → Purpose → Context → Action
```

Tables, charts, evidence lists, workflow instructions, diagnostics, pagination, and filters remain below the Hero.

## Hero Profile and Hero State

A **Hero Profile** describes the page role. A **Hero State** describes the current operational condition. They are independent concepts.

Approved profile vocabulary begins with:

- `landing` — entry/access orientation;
- `operational-dashboard` — snapshot-backed operational dashboards;
- `operational-workspace` — normal operational workspaces;
- `analytics` — analytical evidence and posture workspaces;
- `inventory-operations` — inventory, governance, and operational resource workspaces;
- `transactional-admin` — create/edit/configuration and administration workflows.

Approved state vocabulary:

- `normal` — the workspace is operational and expected evidence is available for its current scope;
- `blocked` — a required setup or readiness dependency prevents the primary operational workflow;
- `degraded` — the workspace remains usable while one dependency or capability is degraded;
- Landing is an explicit profile exception and does not need an operational state presentation.

The governing rule is:

> **same Profile + same State = same structural Hero grammar.**

A domain may change nouns, values, icons, and destination URLs. It must not change the profile's shell hierarchy, metadata roles, context metric roles, state presentation, or action role.

## Canonical reusable renderer ownership

High-value families must use a high-level profile renderer from `components/page_hero.html` instead of rebuilding the shell from low-level primitives. The first locked profile renderer is:

```jinja
page_hero.operational_dashboard(...)
```

It owns the complete Dashboard Hero composition: shell, layout, identity, title, description, persistent metadata row, context panel, state presentation, two context metrics, and action/footer slot.

Operational metadata is rendered through the shared persistent renderer. Where a profile defines metadata, the same metadata roles remain present in **normal, blocked, and degraded** states. A blocked/degraded readiness panel is additive context and must never remove the left-side metadata row.

Shared blocked Hero-right context composition is owned by:

```jinja
page_hero.blocked_context_body(...)
```

This renderer owns the context panel shell, approved header accessory, exactly two compact readiness metrics, and one concise information strip. Domain wrappers provide semantic values only.

Low-level macros such as `shell_classes()`, `layout_classes()`, `intro(...)`, and `context_metric(...)` remain compatibility primitives for existing families while their profile migrations are performed. New same-context family implementations must not fork a fresh page-local full Hero shell when an approved profile renderer exists.

## Canonical composition

An operational Hero contains:

- one eyebrow;
- one leading icon from `sm` upward; on phone the leading icon is decorative and omitted;
- one authoritative `h1`;
- one concise description;
- **exactly three metadata** items for profiles that define the three-slot operational metadata contract; on phone only the primary item is visible while the remaining items stay present in the DOM and return at `sm`;
- one optional right-side context panel;
- zero to two compact context metrics; on phone the primary metric is visible and secondary detail returns at `sm`;
- one primary action when the profile is interactive.

Explicit exceptions:

- Landing may use two orientation/access metadata items;
- Blocked preserves the profile metadata row and adds readiness/remediation context;
- Degraded preserves the usable operational structure and metadata row while expressing degradation in status/context.

Metadata communicates identity, scope, evidence boundary, or stable operating context. Health/severity belongs in semantic status components.

### Eyebrow and title ownership

The eyebrow supplies **domain/capability/context**. The `h1` supplies the **current page, task, object, or workspace identity**. Together they form one semantic identity and must not restate the same noun phrase.

Canonical pattern:

```text
Eyebrow = where / domain context
Title   = what / current destination
```

Approved examples:

```text
KUBERNETES TENANT → Overview
OBJECT STORAGE INVENTORY → Overview
KUBERNETES ANALYTICS → Capacity
ACCESS → Users
```

Rejected semantic duplication:

```text
OBJECT STORAGE INVENTORY → Object Storage Overview
KUBERNETES TENANT → Kubernetes Tenant Overview
```

Do not repeat domain/capability wording already carried by the eyebrow merely to make the title longer. When an eyebrow already establishes the domain, prefer a concise destination title such as `Overview`, `Capacity`, `Users`, or `Operations`. Titles remain stable across normal, blocked, degraded, and empty states. A title may be more descriptive than the sidebar label only when standalone page identity would otherwise be ambiguous.

This is a semantic rule, not a typography preference. New or materially redesigned Heroes must satisfy it. Active authenticated surfaces are progressively migrated to the navigation-owned vocabulary and deterministic static eyebrow/H1 pairs are verifier-audited for repeated semantic tokens. Legacy surfaces that still duplicate eyebrow/title wording are tracked as UI-standard drift and must not be used as precedent.

## Operational Dashboard Hero Profile

Kubernetes Operations Dashboard and Object Storage Operations Dashboard are the paired reference implementation.

The profile uses exactly three metadata roles:

1. Inventory evidence;
2. analytics/metrics evidence;
3. alert evidence.

The right-side panel uses two semantic metric roles in this order:

1. `Active Scope`;
2. `Data Authority`.

`Data Authority` describes the request-time evidence boundary, not whether a particular observation exists. For the current paired dashboards the authority is `Committed Snapshots`.

The Dashboard Hero action role is **operational source/readiness management**. Kubernetes Dashboard uses the canonical label `Open Cluster Integrations` and destination `integrations.kubernetes`; generic `Add Cluster` wording is prohibited. Other domains may use an equivalent source-management label and route without changing the semantic role. Generic navigation that does not manage readiness/source configuration must not replace it.

The dashboard renderer exposes `data-kaori-hero-profile="operational-dashboard"` and `data-kaori-hero-state="..."` for contract and rendering verification. Its metadata surface exposes `data-kaori-hero-metadata` and `data-kaori-hero-metadata-policy="persistent"` for state-level regression verification.

## Blocked readiness grammar

Blocked state remains profile-specific while repeated geometry stays shared. The Hero remains visible, the left-side operational metadata remains visible, the right context tells the operator why the workspace cannot proceed, and detailed remediation stays immediately below the Hero.

### Operational Dashboard blocked context

The paired Kubernetes/Object Storage dashboards use:

1. `Dashboard Readiness`;
2. domain-specific setup title;
3. semantic `Blocked` status;
4. `Active Scope`;
5. `Data Authority`;
6. one concise setup information strip.

`Data Authority` remains truthful while blocked; it describes the evidence boundary, not successful evidence availability.

### Operational workspace blocked context

Inventory, Kubernetes Operations, Kubernetes Governance, and equivalent Object Storage operational workspaces follow the Kubernetes Operations/Governance reference pattern. The context uses the domain readiness label/title, one resource-availability metric such as `Connected Clusters` or `Registered Systems`, a `Workspace State` value of `Blocked`, and one concise information strip. The shared renderer owns the geometry; domain wrappers own nouns and setup wording.

The section blocker below the Hero uses `components/states/_blocked_state.html` with setup status, concise description, ordered steps when useful, and one permission-aware primary action. Pages with the same semantics must not rebuild a local blocker card. The shared Kubernetes zero-cluster onboarding owner is `components/cluster/_onboarding_banner.html`, and every consumer uses one canonical remediation flow: `Open Cluster Integrations` → `Register Cluster` → `Run Sync`, with the primary action targeting `integrations.kubernetes`. Surface-specific Hero/readiness context may remain domain-aware, but consumers must not override the shared onboarding semantics. The direct `Add Cluster` route remains a separate resource-creation workflow, not the canonical zero-cluster onboarding CTA.

### Analytics blocked context

Analytics uses:

1. `Analytics Readiness`;
2. concise blocker title;
3. semantic `Blocked` status;
4. `Active Scope`;
5. `Missing Evidence`;
6. one concise next-requirement information strip.

Blocked Analytics still renders the profile's three metadata labels through `page_hero.analytics_metadata(...)`. The Kubernetes Storage Analysis regression case is authoritative: readiness may change, but metadata remains visible beside it.

The Hero does not prioritize generic `Current Step` / `Progress` values. Detailed dependency progress is owned by the shared `Analytics Setup Path` surface below the Hero, which shows Complete / Current Blocker / Pending states and the authoritative next action.

## Kubernetes blocker-family lock

Kubernetes has exactly two prerequisite blocker families:

1. **General Kubernetes prerequisite** — Dashboard, Inventory, Operations, Governance, Tenant, and equivalent operational workspaces use the shared cluster blocked Hero context plus the shared cluster onboarding banner. The Hero explains readiness but does not duplicate the remediation CTA; the onboarding banner owns `Open Cluster Integrations → Register Cluster → Run Sync`.
2. **Analytics dependency blocker** — Kubernetes/Object Storage Analytics use `Analytics Readiness` in the Hero plus the shared dependency/setup-path surface below it. Route-level Analytics navigation remains available while blocked so operators can understand the analytical workspace family; normal Kubernetes Analytics Overview may suppress that route row only because its internal summary Content Tabs already own the same peer vocabulary.

A domain must not introduce a third blocked-state geometry or a page-local remediation sequence for equivalent semantics.

## Theme and surface contract

The Hero surface is owned by `.kaori-hero-shell` and `--kaori-hero-background`. Templates must not use `bg-kaori-primary` for the outer Hero shell.

Light mode uses the canonical Bright Violet identity surface. Dark mode uses the controlled tonal gradient defined in `components/DARK_MODE.md`; it is the only approved authenticated-page gradient.

Internal surfaces remain component-owned:

- `.kaori-hero-panel` — right context panel;
- `.kaori-hero-tile` — metric cards, leading/context icons, supporting information;
- `.kaori-hero-chip` — eyebrow and metadata labels.

## Technical geometry

v1.8 defines one shared responsive Hero authority with a phone-native compact composition and the established geometry from `sm` upward.

| Element | Phone `<640 px` | `sm+` / desktop |
|---|---|---|
| Outer shell | `.kaori-hero-shell p-4` with no minimum-height floor | `sm:min-h-[15.5rem] sm:p-5 lg:min-h-[17.5rem] lg:p-6` — 248 px / 280 px minimum from `sm` |
| Outer radius | `rounded-2xl` | unchanged, 16 px |
| Internal grid | `gap-4` with no minimum-height floor | `sm:min-h-[13rem] sm:gap-5 lg:min-h-[14.5rem]` |
| Intro composition | one content column; decorative leading icon omitted | two-column icon/content grammar restored at `sm` |
| Desktop layout | single stacked flow | `xl:grid-cols-12`, content 7 / context 5 |
| Context panel | compact `p-3 gap-2.5`, no minimum-height floor | `sm:min-h-[13rem] sm:p-4 sm:gap-3` |
| Metric grid | one visible primary metric; secondary metric remains in DOM but hidden | `sm:grid-cols-2 sm:auto-rows-fr`, both metrics visible |
| Metadata row | one visible primary item; remaining items remain in DOM but hidden | all profile metadata items visible from `sm` |
| Footer slot | `mt-auto min-h-10` when present | unchanged |
| Context action | `h-10` | unchanged |

Phone compaction is presentation-only. It must not remove the page title, primary scope/readiness evidence, semantic status, or primary action.

The right panel retains the same 12 px row rhythm. Do not add page-local height, padding, margin, radius, or breakpoint compensation.

## Technical typography

| Element | Tailwind owner | Effective typography |
|---|---|---|
| Eyebrow | `intro()` / `eyebrow()` | 12 px, semibold, uppercase |
| Title | `title_classes()` | 24 px / 32 px line height on phone; 36 px / 40 px from `sm`, bold |
| Description | `description_classes()` | 14 px / 24 px on phone; 16 px / 28 px from `sm`; natural wrapping below `sm`; one untruncated visual line from `sm` (640 px) |
| Metadata label | `meta_label()` | 12 px semibold, 32 px minimum height |
| Context eyebrow | `context_panel_eyebrow_classes()` | 12 px semibold, uppercase |
| Context title | `context_panel_title_classes()` | 16 px semibold, 24 px line height |
| Status badge | `context_status_badge()` | 12 px semibold, 28 px minimum height |
| Metric value | `context_metric_value_classes()` | 18 px semibold, 24 px line height |
| Context action | `context_action_classes()` | 14 px semibold, 40 px height |

Page templates must not add arbitrary Hero typography overrides. Phone compaction is owned only by the shared Hero macros; page-local mobile title, description, metadata, or context forks are prohibited.

## Context panel accessory registry

Exactly three top-right header accessory variants are approved:

1. **Action Icon Box** — interactive icon-only immediate context action;
2. **Context Icon Box** — non-interactive domain/identity/scope marker;
3. **Status Badge Box** — non-interactive semantic readiness/health/lifecycle state.

Do not invent a fourth header-accessory geometry.

### Accessory decision rule (#5394 / #5398)

Choose by meaning, not by domain or visual preference.

| Context meaning | Required accessory |
|---|---|
| Qualified health, readiness, lifecycle, evidence or execution authorization | Status Badge Box, backed by the owning committed evidence or policy |
| Blocked or degraded prerequisite | Status Badge Box with truthful label/tone |
| Identity, scope or authority only, with no qualified overall state | Context Icon Box |
| Distinct immediate action not duplicated by the footer | Action Icon Box with accessible label |

Do not infer Ready from registration, record counts, or the presence of a connection. Scope-only examples include Welcome access scope, Settings presentation/release identity, recent account activity, credential ownership, and Jobs/Data Lifecycle control boundaries where no qualified overall status is supplied. Account overview lifecycle and Kubernetes Administration control status use the actual source status rather than an identity icon. OpenBao connection readiness is independent of credential authority. Avoid repeating the same status in the badge and metric; use the metric for explanatory evidence or a separate prerequisite. Preserve the normal operational-dashboard scope-only icon and existing blocked setup ownership. The three accessory renderers expose `data-kaori-hero-header-accessory` values `status`, `context`, and `action` for contract and browser inspection.

### Integration navigation CTA contract

Navigation to an Integration landing/registry uses **Open**, not Manage, Review, or Configure. Use one label per exact destination. Register, Manage Connection, Configure, Validate, Review Evidence and Back to Registry remain distinct workflow actions. A link to inventory is not an Integration link.

The shared `page_hero.integration_navigation_label(endpoint)` and `page_hero.integration_navigation_icon()` resolve the canonical label and plug-zap icon; `page_hero.integration_navigation(endpoint, permitted)` renders the existing full-width CTA only for a known destination and explicit permission. Unknown destinations and denied permissions render no navigation. Route decorators remain the security authority; callers must pass the owning destination's permission decision. Do not change a route just to shorten its label.

| Existing destination | Canonical CTA |
|---|---|
| integrations.kubernetes | Open Cluster Integrations |
| integrations.storage | Open Storage Integrations |
| integrations.registry | Open Registry Integrations |
| integrations.source_control | Open Source Control Integrations |
| integrations.secrets_management | Open Secrets & PKI Integrations |
| vault.index | Open Vault Integrations |
| integrations.ansible | Open Ansible Integrations |
| integrations.observability | Open Observability Integrations |
| integrations.metrics_sources | Open Metrics Source Integrations |
| integrations.alertmanager | Open Alertmanager Integrations |
| notification_channels.index | Open Notification Channels |

A capability-neutral Automation or Secrets CTA may only be used if its destination actually covers that capability. Existing provider-specific registry routes remain explicitly named. Additional destinations require source/permission qualification before registry extension. Shared `operational_dashboard` and `context_card` callers pass `integration_endpoint` and `integration_permitted` with legacy action label/href set to `none`; the shared renderer owns the canonical link. Dynamic alert-source destinations are resolved only from qualified, allowlisted endpoint names.

When a below-Hero prerequisite blocker owns registration/setup, the Hero explains the state and omits the duplicate navigation or registration action. A separate read-only review workflow remains accessible where authorized. The Infrastructure Automation pilot uses policy-backed Not Admitted with separate Source Setup and Approval metrics; it does not claim that source registration proves execution readiness. Kubernetes migration #5406 retains the legacy canonical action label/href arguments for existing source-contract compatibility; the explicit Integration endpoint and permission take precedence and the registry exclusively renders the CTA. Compatibility callers migrate in issue-scoped batches; no global parity claim until the active consumer census and visual qualification are complete.


`context_card(...)`, `context_card_body(...)`, and `blocked_context_body(...)` enforce **exactly two compact metrics** through `metrics[:2]`.

## Content density

Copy budget is canonical and executable:

- description boundary: 7–15 words, preferably 8–12 words, maximum 68 characters;
- description form: one action-oriented complete sentence with no manual line break;
- non-phone rendering: exactly one natural visual line from the canonical non-phone viewport matrix upward, with no `nowrap`, ellipsis, clipping, hidden overflow, or page-local typography shrink;
- right-panel title: 2–4 words;
- status label: 1–3 words;
- metric label: 1–3 words;
- metric helper: optional and concise.

**Secrets & PKI source gating:** Inventory and Lifecycle & Assurance also reuse `page_hero.blocked_context_body(...)` when no eligible Vault Integration exists. Registration is not committed inventory; no-source pages keep their title, sidebar route and readable reason for blocking while operational metrics stay gated. Integrated states retain the approved existing right-panel semantics, and independent evidence cannot be invented. The existing Hero verifier and authenticated 1440 × 900 browser evidence protect this condition.

For a blocked Dashboard, its Hero-right information strip is a concise next-action summary only; the shared below-Hero prerequisite blocker owns complete setup steps and permission-aware navigation. A two-line Hero instruction is a visual QA failure even when the static primary-description budget passes. Do not use `nowrap`, ellipsis, clipping or page-specific font reduction to obtain a false single-line PASS. Secrets & PKI Overview is a specific regression case: missing qualified KV v2 inventory must render `components/states/_blocked_state.html` rather than a dashed empty-state panel.

For compact right-side evidence cards at the canonical **1440 × 900** workspace baseline, visible metric values and the information strip must remain **natural single lines** at their shared type scale, without `nowrap`, ellipsis or clipping. This is a *rendered geometry* requirement, not an unconditional 68-character guarantee: shorten summary labels or rebalance content using approved components; preserve complete provider/evidence diagnostics in the below-Hero detail. At smaller breakpoints, retain the existing responsive, readable wrap and visibility rules. The Secrets & PKI Lifecycle negative regression locks bounded KV v2/PKI hero summaries and an evidence caveat; authenticated Playwright verifies the actual line boxes at 1440 × 900.

Reference examples are `Review health, capacity, alerts, inventory, and prioritized actions.` and `Review report execution, artifact readiness, storage, and lifecycle state.`

Word count and the maximum 68 characters are executable copy-density boundaries. The rendered non-phone single-line invariant is the visual authority: fitting the character budget alone is not sufficient if the text still overflows or wraps at the canonical non-phone viewport matrix. The 8–12 word range is preferred for scanability. Descriptions remain action-oriented and start with an imperative-style action verb; semantic clarity remains mandatory. Long evidence explanations belong below the Hero.

## Dynamic and HTMX behavior

The Hero is a stable page anchor. Filtering, pagination, polling, runtime refresh, inventory synchronization, validation, and background jobs must not replace or collapse it.

A lazy right-side context partial may update only its owned context region while preserving shell dimensions. State changes must not remove a profile-defined persistent metadata row.

## Empty, Blocked, and Degraded behavior

Provider-prerequisite blocking follows the locked cross-domain contract in `PROVIDER_PREREQUISITE.md`.
A missing provider does not change route navigation, Hero identity, or profile metadata roles. The Hero-right
blocked context is readiness-only; the below-Hero provider setup blocker owns the full remediation action.

The Hero remains visible when no records exist or a dependency is blocked/degraded.

Blocked state communicates setup/readiness and does not pretend normal operational evidence is available. Degraded state preserves the usable workspace and expresses dependency degradation through status/context. For operational profiles, persistent metadata remains present in normal, blocked, and degraded states. Full remediation workflows remain below the Hero.

## Accessibility

- exactly one `h1` per page;
- visible keyboard focus;
- status communicated by text/icon, never color alone;
- context `<aside>` has a meaningful accessible label;
- decorative icons use `aria-hidden="true"`;
- dynamic values remain readable and are not silently truncated.

## Public macro contract

### Profile renderers

- `operational_dashboard(...)`

### Persistent metadata renderers

- `persistent_metadata(...)`
- `analytics_metadata(...)`

### Shared blocked context renderer

- `blocked_context_body(...)`

### Compatibility shell and identity primitives

- `shell_classes()`
- `layout_classes()`
- `content_classes()`
- `aside_classes()`
- `intro(...)`
- `title_classes()`
- `description_classes()`
- `metadata_row_classes()`
- `meta_label(...)`

### Context panel primitives

- `context_panel_classes()`
- `context_card(...)`
- `context_card_body(...)`
- `context_status_badge(...)`
- `context_header(...)`
- `context_header_action(...)`
- `context_header_status(...)`
- `context_panel_metrics_classes()`
- `context_metric(...)`
- `context_info(...)`
- `context_actions_classes(...)`
- `context_action_classes()`
- `context_single_action_classes()`

Compatibility primitives are not permission to create a new same-context family fork. Profile renderers and shared blocked context ownership take precedence wherever defined.

## Domain extensions

Domain documents may constrain content but cannot override shared geometry or typography.

- Kubernetes Analytics: `components/ANALYTICS_HERO.md`
- Operational Dashboard: `patterns/OPERATIONAL_DASHBOARD.md`

## Enforcement and migration guardrail

The verifier must:

- verify canonical implementation and documentation tokens;
- verify required/removed macro ownership;
- verify every compatibility shell still composes canonical primitives;
- verify paired Operational Dashboard pages call the single shared profile renderer and do not locally assemble the shell;
- verify shared blocked-context wrappers do not rebuild context-panel geometry locally;
- verify Analytics metadata uses the persistent shared renderer and remains outside blocker branches;
- enforce the description target and hard boundary for every Hero description that can be resolved deterministically from source;
- require the shared `kaori-hero-description` marker so browser tests can verify natural one-line rendering and overflow without page-local selectors;
- audit shared profile-renderer descriptions at their call sites instead of bypassing copy checks because composition is centralized;
- reject unmanaged Hero-like local surfaces that bypass the component;
- report compatibility-shell, profile-consumer, and description-audit counts separately.

The canonical verifier enforces the 7–15 word boundary, maximum 68 characters, one complete sentence, action-oriented wording, no manual line break, shared description-marker ownership, with browser-proven natural single-line rendering. Browser evidence remains responsible for proving that the rendered line fits without overflow at canonical non-phone widths. The preferably 8–12 words range is an editorial target for scanability within that executable boundary.

Integration domain descriptions are audited from `app/definitions/catalogs/integrations/taxonomy.yaml` because `app/templates/integrations/domain.html` renders those descriptions dynamically. Other source-controlled dynamic Hero copy must gain an equally explicit audit path when introduced.

A family migration to a profile renderer must add family-level parity contracts before removing its compatibility composition.

## Change procedure

A Hero-standard change must update, in the same work item:

1. `app/templates/components/page_hero.html`;
2. this document;
3. affected domain/pattern documents;
4. `scripts/verify_hero_component_standard.py`;
5. `docs/design/components/DARK_MODE.md` only when theme behavior changes;
6. Hero/dark-mode/family contract tests;
7. the current Hero alignment audit when the decision materially changes ownership.

Run:

```bash
python scripts/verify_hero_component_standard.py
python -m pytest -q \
  tests/contracts/design/test_hero_component_standard_contract.py \
  tests/contracts/design/test_dark_mode_standard_contract.py
```

## Review checklist

- profile and state are explicit for a profile-managed family;
- same Profile + same State has one composition;
- one `h1` and one concise 7–15 word description, preferably 8–12 words, action-oriented, no more than 68 characters, and one visual line at canonical non-phone widths;
- operational profile metadata is persistent in normal, blocked, and degraded states;
- phone presentation keeps primary metadata/context evidence visible while secondary detail is restored from `sm`;
- context panel has no more than two metrics;
- one primary action preferred and its semantic role matches the profile;
- no page-local Hero geometry or typography fork;
- dynamic Hero description sources have a deterministic verifier path;
- Hero remains stable during HTMX/background activity;
- technical identifiers preserve source casing;
- documentation, verifier, and family contracts are synchronized.

## Optional Hero-integrated capability navigation (#5728, visual pilot)

Notification Channels is the first opt-in consumer of the Native Violet Hero Navigation refinement. Preserve the existing padded Hero body, min-height floors, identity, metadata, context and action semantics using `shell_classes(navigation=true)` and `navigation_body_classes()`. The shared `navigation_footer()` call slot is inside the same outer Hero, with a subdued white 5% translucent surface, a white 15% top separator and no detached navigation surface. The Soft Glass tonal refinement uses a 16% dark selected tint with a 30% white outline, keeping inactive foreground at 95% opacity and hover slightly darker to maintain readable contrast on the light Hero. These are local shared Hero navigation treatments, not changes to global Hero palette tokens. This tonal refinement supersedes the solid brand-dark stripe in #5735 and keeps the Hero CTA visually primary. It accepts the existing URL-owned Integrated Workspace Tabs renderer in Hero surface mode; the selected translucent control with a light outline and transparent inactive controls retain readable foreground text, visible white keyboard focus and horizontal scrolling. The footer follows the identity/context body and is not a new Hero profile, tab style or route owner. Existing non-opt-in Heroes and other level-3 navigation remain unchanged until visual acceptance and a scoped migration.
