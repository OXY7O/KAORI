# KAORI Info Tip Standard

## Purpose

`components/info_tip.html` is the canonical compact guidance pattern for dense forms and operational controls where permanent helper copy would make the interface unnecessarily tall.

The default trigger remains compact **icon-only** with Lucide **info** (information glyph, never a question-mark icon) for field-level and dense inline context. For table/card/section **title-level** guidance, the approved standard is an explicit compact Violet **info + Guide** label immediately beside the title, using `info_tip.render(..., variant='guide')`. This is not a separate header action: reuse the same non-modal popover, content, and event controller. Do not add independent **Status Guide**, **Membership Guide**, or **Group Guide** action buttons.

The Guide trigger follows compact label geometry (`rounded-md`, not a full pill), with a subtle Violet surface, 12px text, a small info glyph and restrained hover/focus treatment. Both Info Tip variants share a restrained `rounded-lg` popover with soft border/elevation, a clear icon-and-title header, 14px readable description and separated supporting rows. Desktop target widths are 384px for icon help and 416px for Guide help; `max-w-[calc(100vw-2rem)]` shrinks either variant inside narrow viewports, and existing max-height/vertical scrolling keeps longer glossaries usable. The shared portal/controller remains authoritative for viewport positioning and dismissal. Reuse KAORI semantic tokens for dark mode; never introduce page-local help styles.

Legacy `button_text` Info Tips remain available for exceptional use cases. Default field and inline triggers stay compact and use the **info** glyph; do not substitute `circle-help` or question-mark help. For a **disabled table action**, use `info_tip.render(..., button_text='Reactivate', button_classes=table_ui.action_classes() ~ ' opacity-60 !cursor-help', variant='action', trigger_icon='user-check')` **instead of rendering an extra icon beside a disabled button**. The entire action-shaped control becomes the focusable guidance trigger, retaining its original action icon and disabled appearance; because it renders `type="button"`, it never submits a mutation. Supported actions remain real submit buttons. The shared anchored popover is responsible for hover, keyboard and touch. This pattern explains an unavailable action and must never be used to bypass required workflow state or authorization checks.

## Use

Use an Info Tip for contextual guidance that is helpful but not required to identify a field:

- derived/default values;
- scope rules;
- ownership or provider boundaries;
- non-secret delivery behavior;
- shared status vocabulary;
- lifecycle explanation already enforced server-side.

Do **not** hide validation errors, destructive confirmation, security incidents, stale evidence, or required workflow state inside an Info Tip. Those remain persistent callouts.

## Placement

For genuinely field-specific guidance, the icon trigger may sit inline beside the field label. When two or more controls share the same source, ownership, naming, lifecycle, or selection semantics, prefer **one consolidated Info Tip in the owning form/card/section header** instead of repeating a trigger on each control.

The Namespace Provisioning Allocation Change workspace applies this same
title-adjacent Info Tip pattern to its Native Allocation Change, Native
Governance Cutover, Capsule Governance Overview, Capsule Tenant Quota Governance,
and Capsule Shared Allocation Governance sections. Capsule status/authority
badges remain independent of the help trigger; do not position title-level
contextual guidance in the far-right header action corner. The Capsule
Governance Overview uses the same semantic bordered card shell, padded header,
Violet icon/title/Guide/badge geometry and padded body as its quota governance
peers, not a compact page-local title or badge.

For a form/card section, place the trigger **immediately beside the section title** so the same visual grammar is used across Tenant, Operations, Governance, Integrations, and future domains. The owning surface must permit visible overflow for the desktop hover preview; do not trap the preview inside an `overflow-hidden` card. Rounded visual containment should be preserved by the card/header geometry rather than by clipping the Info Tip.

For Kubernetes Secret Operations, the selected Secret heading on the replacement content form is also a title-level owner: render its contextual replacement guide with `variant='guide'`. Keep actual secret type, namespace/key count, write scope, validation and hidden-value safeguards visible outside the popover; do not change field-specific icon help or operational behavior.

For Tenant Operations, the Operations Estate indicator label is a committed
four-dimension count; Operational Control has one title Guide, and the
Provisioning tab's Namespace Provisioning Registry owns its own Guide through
`title_extra` alongside a separate filtered Results label. Do not reuse
the indicator badge as a record count, duplicate Guide triggers or place
a Guide among the registry header actions.

The Tenant Operations **Runs & Evidence Registry** and **Namespace & Allocation Drift**
each have one title-owned Guide in `title_extra` while preserving their own
filtered Results label, scope filters and pagination. The Activity tab uses three distinct canonical capability destination cards
(Activity Audit, Intelligence, Reports) rather than repeating one undifferentiated
two-card layout. Reuse shared block surfaces and canonical metadata labels with
larger Violet icon anchors, concise descriptions and bottom-aligned full-width
actions; links must remain owned by their external capability and must not
duplicate evidence, audit or reports in Tenant Operations.

For a canonical registry with shared status or lifecycle vocabulary, place one **Guide label** Info Tip **beside the registry title** through the shared table-header `title_extra` slot. The registry card opts into visible overflow while the table itself stays inside its dedicated `overflow-x-auto` container. Header actions remain reserved for operational actions such as Clear Filters, Add, Create, or navigation.

On **Resource Profile / Namespace** screens, the Create Resource Profile form, Resource Profile Registry, Tenant Allocation Overview, Namespace Administration workspace and Namespace Provisioning Registry each own a single title-adjacent Guide. Registry Guides use `title_extra` and retain separate live-free `Results` counts; the two independent admin/creation headings use shared header Guide placement without repeating existing inner section help. Namespace Estate displays `table_label.result_count(namespace_total)` from committed Namespace record scope; this is not a live cluster count or a count of KPI dimensions. Its Namespace Records and Drifted KPI helper copy stays compact, while authoritative provider/committed evidence distinctions remain explicitly available via the workspace Guide and status callouts. No Guide changes allocation admission, provider authority, or source state.

For **Kubernetes Tenant**, title-level guidance in Tenant Setup, Discovery, Membership, Access, Credentials, Resource Profiles, Capacity Policy/Budget and Namespace Provisioning/Allocation sections uses the same compact Guide label. **Capsule Initial Owner** consolidates Owner Kind and Owner Subject explanations into one title-adjacent Guide because both fields describe the same provider ownership boundary; the field labels and required ownership state remain visible without hovering. Within Tenant Access Inventory, exactly five title Guides belong to Namespace Access Registry, Credential Lifecycle, Access Grant Registry, External Capsule Access Inventory, and Native Namespace RBAC Inventory; the introductory Effective Namespace Access card remains Guide-free to avoid duplicate guidance. The inventory Guides distinguish committed non-secret KAORI state from provider-authoritative RBAC/Capsule inspection evidence. Other genuinely field-specific principal/selection help and row-specific reconciliation evidence remain icon-only. The four Resource Profile resource-group disclosures render their Guide beside the heading **inside the summary**, never as a detached `Section help` row below it. Activating that Guide must not toggle the disclosure; the chevron and summary area still operate normally. Preserve required inline status/error guidance outside popovers.

## Integration provider Overview — Inventory-style indicator

For all seven provider landing pages (Kubernetes, Metrics Source, Alertmanager,
MinIO, Harbor, Vault, GitHub), the shared
`integrations/components/_provider_frontpage.html::overview` places a
**compact inventory-style `4 Indicators` metadata label** immediately beside
its title, derived from `metrics|length`, using
`components/table_label.html::metadata_label`. This replaces the former
title-level **Guide** label following the 2026-11-14 operator Visual UAT.
Do not hardcode the count, create a new pill, or copy page-specific CSS.

The Overview title has **no adjacent Info Tip icon or Guide** after the
Indicators label. The 2026-11-14 operator screenshot explicitly removes that
redundant control from all seven provider landing Overviews. Scope, provider
authority and independent evidence boundaries remain available in the provider
details and the existing Integration Coverage / Connection Registry Guides.
The shared Overview macro keeps its legacy provider-context parameters for
call-site compatibility, but deliberately does not render a separate tooltip.
Do not restore the old three-column explanation footer, create an unlabeled
icon-only title trigger, or hide status/actions behind help.

Provider descriptions use concise, semantically accurate sentences; Metrics
Source Overview uses "Govern provider-neutral Metrics Sources, query routing,
and consumer bindings." to fit a desktop line naturally without forced
`nowrap`, clipping or font shrinking.

## Integration provider Registry — title-level Guides

Six canonical registry headers (Kubernetes, Metrics Source, Alertmanager,
MinIO, Harbor, GitHub) receive one standard title-adjacent **Guide** through
`integrations/components/_provider_registry.html::registry_header`. It uses
`components/info_tip.html::render(..., variant='guide')` with a unique
loading-id-scoped trigger, preserves result-count labels, and explains registered
connection scope, external provider authority, and the separation of Full
Validation, runtime, inventory and consumer evidence. The Vault Connection
Registry already owns exactly one title Guide through
`table_ui.inventory_block_header(title_extra=header_guide)` and is **not**
wrapped in another Guide. This alignment follows the standard Inventory
registry `title_extra` pattern without forking shared UI components.
The Guide stays by the title, not in the Clear Filters/action area.

## Integration Workspace heading — no duplicate Guide

All seven provider Integration landing pages (Kubernetes, Metrics Source,
Alertmanager, MinIO, Harbor, Vault, GitHub) use the shared
`components/integration_workspace_tabs.html` adapter. Its section heading
remains **outside** the operational card: **Provider Connections & Coverage**
with the concise description **Monitor provider readiness, committed coverage,
and registered connections.** This outer heading uses icon-free semantic
typography and responsive spacing instead of duplicated provider templates.

Inside the card, the existing **Integration Workspace** header retains its
icon, title, and short explanatory sentence, but deliberately has **no second
Guide**. The provider-owned **Integration Overview** directly above has an
Inventory-style four-indicator metadata label **without** an extra Info Tip.
The selected **Connection Registry** has one canonical title Guide; duplicating
it in the outer Integration Workspace adds redundant interaction. This decision
supersedes the old inner-workspace Guide test following #4544. Keep
readiness, validation failures, and permissions visible outside popovers.

The shared `integrations/components/_workspace.html::section_header` retains
optional `title_extra` for other approved title-level help consumers, but the
integration workspace adapter no longer supplies it. Both provider tabs, their
URL-backed state, HTMX/Alpine behavior, default five-row pagination, counts,
and connection authorization remain unchanged. No new script or page-local
Guide may be added to compensate for the removed duplicate.

## Provider detail heading Guides — cross-provider parity

The four primary connection-detail titles under Configuration,
Validation & Capabilities, Runtime & History, and the authority-specific
fourth domain each carry one canonical title-adjacent Violet `Guide` across
**Kubernetes, Metrics Source, Alertmanager, MinIO, Harbor, Vault and GitHub**.
Kubernetes **Capsule Cluster RBAC Bootstrap** has a fifth, dedicated Guide
because its governed access-profile check is a separate operator task.

The shared `integrations/components/_provider_configuration_contract.html`
owns Connection Contract Guide for its five provider consumers. Kubernetes
uses its owned connection contract partial, while GitHub already uses
`integrations/components/_workspace.html::section_header(title_extra=...)`.
Validation and runtime headers reuse
`components/connection_validation_header.html::render(title_extra=...)`;
provider-owned fourth-domain titles use the same
`components/info_tip.html::render(..., variant='guide')` adjacent to the title.
GitHub and Vault existing Guides remain singular and unchanged.

Guide content explains provider authority, committed evidence boundaries and
operational scope; readiness, error, deletion blockers and executable actions
remain visible without hovering. Do not add Guide to each subordinate metric
card or to the inner Integration Workspace header, whose duplicate Guide was
explicitly removed in #4544. Reuse the existing popover controller for
hover/focus/touch/Escape and viewport handling in light/dark mode.

## Provider detail heading Guides — GitHub UAT reference

Canonical GitHub connection detail sections use the **same title-adjacent
Violet info + Guide control** as Tenant Membership Registry and the
provider Integration Overview. This is a labeled **Guide**, not a standalone `?`,
circle-help, or unlabelled `i` icon:

- **Connection Contract** — `integrations/source_control/github/uat_detail.html`
  passes an `info_tip.render(..., variant='guide', placement='right')`
  through `integrations/components/_workspace.html::section_header(title_extra=...)`.
- **GitHub Full Validation** —
  `integrations/source_control/github/partials/_detail_validation.html`
  passes the same variant through
  `components/connection_validation_header.html::render(title_extra=...)`.
- **Repository Inventory & Lifecycle** —
  `integrations/source_control/github/partials/_detail_inventory.html`
  follows the same shared connection header contract.

The **visible result** must contain
`data-kaori-info-tip-variant="guide"`, the icon `data-lucide="info"`,
and the adjacent literal label `Guide` inside the same trigger button.
Confirm those in the **rendered DOM**, not just from template text or the
presence of `info_tip.render`. A title-level Guide must be passed
**explicitly**, because the shared macro's default `variant='icon'` is
reserved for narrow field/row guidance. Keep the title and the Guide in
the same responsive header group and outside the far-right action slot.

If a Dev Container screenshot still shows an isolated `?` or `i`
beside these titles while the current template has `variant='guide'`,
verify the running checkout is at the **latest holding UAT SHA**, restart
the application/template-rendering process if necessary, then reload the
page and inspect the actual button DOM. Do not introduce local icons, CSS,
JS or a competing hover implementation to disguise stale templates.
The existing `info_tips.js` controls hover, focus, touch, Escape and
viewport positioning. This provider-specific visual acceptance is distinct
from field-level icon-only help.

## Interaction and responsive behavior

Info Tip uses **one non-modal anchored popover** for every input method.

- **desktop hover** opens the shared popover from the icon or Guide pill;
- **keyboard focus** opens the same popover;
- **click/touch** toggles the same popover;
- **Escape**, outside click, HTMX replacement, resize, or scroll closes it.

The hover controller briefly defers dismissal when the pointer crosses the small trigger-to-panel gap, allowing long glossary panels to be reached and scrolled without pinning. Guide buttons inside disclosure summaries intercept the summary activation default, while the summary itself stays keyboard-operable. The shared `info_tips.js` controller temporarily portals the popover to `document.body` for ordinary pages, or into the closest open native `<dialog>` when its trigger belongs to a modal top layer. It positions the preview from the trigger, flips above when needed, and clamps it to the viewport. The optional `placement='top'` explicitly prefers an above-trigger preview for boundary Guides anchored to a bottom navigation footer, falling back below only when the upper viewport cannot accommodate it. Other `left`/`right` placements retain below-first behavior. This keeps field-level help visible inside Notification Channel dialogs without adding a second tooltip implementation. The same element supports desktop, touch, and keyboard paths; ordinary card/table overflow does not clip the preview.

Info Tip is deliberately non-modal: it never traps focus and never owns confirmation or workflow actions. If content requires a form, destructive acknowledgement, security decision, or long interactive workflow, use the relevant KAORI dialog/callout pattern instead.

The Jobs Configuration and Data Lifecycle domain-navigation footers use the same compact **Execution Boundary + Guide + Jobs & Executions** presentation. A Guide beside the visible footer label opens above; it keeps the full canonical boundary description. Jobs search owns the filtered/total count, so the footer stays one line without nested horizontal scrolling. On narrow viewports, the visible boundary label may truncate while the Guide's accessible title and content remain complete.

Inactive guidance must not reserve document or table layout space.

## Content

Use one short title, one concise explanation, and only a few supporting points. Render the explanation and supporting points with a consistent readable text hierarchy, soft row separators, wrapping for long values and enough whitespace to scan a glossary without treating each line as a new card. The item content remains domain-owned plain text (no inferred status severity or HTML interpretation). Avoid oversized triggers, heavy blue treatment, or floating icons disconnected from context.

## Accessibility

The trigger is a real button with `aria-expanded`, `aria-controls`, and `aria-describedby`. Keyboard focus/activation and pointer/touch users all receive the same non-modal popover. The popover uses `role="tooltip"` and does not trap focus.

## Example

```jinja
{% import "components/info_tip.html" as info_tip %}

{% set title_info %}
    {{ info_tip.render(
        'tenant-registry-status-tip',
        'Tenant Registry status',
        'Lifecycle is committed Tenant state; Actions show current operation readiness.',
        [
            'Ready — Tenant governance is active.',
            'Blocked — the Tenant stays valid while an action fails closed.'
        ],
        placement='right',
        variant='guide'
    ) }}
{% endset %}

{{ table_ui.inventory_block_header(
    'building-2',
    'Tenant Registry',
    'Committed Tenant ownership and lifecycle state.',
    'tenant-registry-loading',
    'Refreshing Tenant Registry',
    none,
    none,
    title_extra=title_info
) }}
```

## Rollout boundary

Apply the Guide variant to **title-level** Inventory and registry help (Kubernetes, Object Storage, Artifact Registry, Tenant) without changing field-level triggers or replacing semantic state badges. The tooltip contents are existing domain-owned guidance: the UI component must not invent help instructions, alter provider evidence, or change access policy. Reuse one controller for hover, focus and touch; no new JavaScript dialog or duplicate event listeners.

## Dense registry boundary

Do not place a multi-line Info Tip **inside a table row or its overflow-x container**. A shared glossary belongs in the block header. Genuinely row-specific operational evidence may use the existing native-dialog detail pattern when that evidence cannot be summarized by the shared vocabulary.


### Notification Channels — metadata before Guide (#5308)

Use ordinary metadata on Delivery Overview, Channel Registry and Delivery Evidence Boundary; their guidance belongs to the corresponding Recent Delivery, Channel Inventory/Archived Channels and Delivery Records content headers. Where a result count exists, render it before the Guide using the shared `inventory_block_header` optional trailing `guide` slot. The preview uses its actual visible record count. Provider-specific setup Guide buttons and all existing help interactions remain unchanged.


### Table title label order — application-wide (#5345, 2026-11-28)

When a table title has ordinary metadata or filtered Results and a Guide, render every ordinary label before Guide in the actual template order. Shared `inventory_block_header` renders Results before the backward-compatible `title_extra` and trailing `guide` slots. Prefer `guide` for newly authored table help, and keep any ordinary metadata in `title_extra` before it. Integration `provider_registry.registry_header` follows the same rule, and direct table title rows use Results/metadata before `info_tip.render(..., variant='guide')`. This does not move actions into title rows, add counts where evidence is absent, change field-level help, or alter the shared popover behavior.

### Integration Capability Registry Guide parity (#6349)

Each provider connection detail Capability Registry has one title-adjacent
Guide explaining the committed provider capability scope, View More evidence,
and independent authorization boundaries. Use the shared Info Tip macro with
`variant='guide'` and `placement='right'`, unique local IDs, and the existing
flex-wrapped title row. Keep Clear Filters leading in the right-side header
actions; do not place the Guide there. Ansible uses the equivalent shared
registry header in all three validation views (#4842). OpenBao uses its
existing Connection and Readiness heading, without inventing a capability
registry. This rule does not add duplicate Guides to provider Overview or
inner workspace shells, table rows, or ordinary status labels.
