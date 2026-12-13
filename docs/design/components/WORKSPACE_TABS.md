# KAORI Tab Style 1 — Integrated Workspace Tabs

## Identity

- Review name: **Tab Style 1**
- Semantic key: `integrated-workspace`
- Component: `app/templates/components/workspace_tabs.html`
- Reference implementation: Kubernetes Operations Dashboard

The numeric name is convenient during UI reviews. The semantic key is the stable implementation identifier used in code and documentation.

## Purpose

Tab Style 1 provides integrated navigation between peer sections inside one operational workspace. The tabs form a flat navigation row aligned with the application header or owning workspace, without a detached rail, card, or independent shadows.

Use this style when each tab represents a peer view of the same resource scope, operational context, or workspace. This includes server-rendered **level-3 route peers inside one sidebar capability** such as Kubernetes Inventory `Overview · Topology · Nodes · ...`.

## Required behavior

- Use `role="tablist"`, `role="tab"`, and matching `role="tabpanel"` semantics.
- Each tab owns `aria-controls`, selected state, and focus state.
- The active tab is represented in the URL, for example `?tab=capacity`.
- Scope, filter, and HTMX refreshes preserve the active tab.
- Invalid tab values resolve to the module default.
- Panels remain in semantic DOM order and only the active panel is displayed.
- Arrow Left/Right move and wrap focus across peer tabs; Home selects the first tab and End selects the last tab.
- The shared component exposes `data-kaori-tab-variant="integrated-workspace"` for audit and regression checks.

## Usage

```jinja
{% import "components/workspace_tabs.html" as workspace_tabs %}

{% set tabs = [
    ('overview', 'Operations Overview', 'layout-dashboard'),
    ('capacity', 'Capacity & Demand', 'gauge'),
    ('signals', 'Signals & Actions', 'siren'),
    ('reporting', 'Reporting', 'file-text')
] %}

{{ workspace_tabs.render(tabs, prefix='kubernetes-dashboard') }}
```

The owning page supplies `activeTab`, `setTab()`, and `moveTab()` state and renders panels with matching IDs. For a page-owned above-Hero peer navigator that must retain client-side switching, use `render(..., header=true)` inside `header_band_classes()` with `data-kaori-page-navigation-header`. Kubernetes Administration retains its Alpine state, keyboard semantics, URL state and lazy HTMX hydration. Both client and server header modes share the same class macros and suppress supplementary badges; local mode remains the default.

## Flat Modal Tabs

Use `render(..., modal=true)` for peer views in a native dialog navigation slot directly beneath a bordered header, such as the Kubernetes RBAC setup reference. The shared component owns square tab geometry, a transparent active surface, Violet text and bottom underline. No rounded top corners, pill, raised surface or independent shadow. Inactive tabs are neutral; keep the existing 44px interaction height, inset focus ring, horizontal overflow and local Alpine keyboard controller. This is a modal presentation of Tab Style 1, not a new tab family. Do not combine with `header=true`; page, route and query-backed modes are unchanged.

## Server-owned route mode

`render_navigation()` is the canonical mode for server-rendered peer routes.

Use it when:

- sidebar level 1/2 already establishes workspace and capability identity;
- each level-3 item is a real route;
- the route row should feel attached to the workspace rather than floating above it;
- active state is server-owned with `aria-current="page"`.

Tuple shape:

```text
(key, label, icon, badge, href)
```

This is the canonical KAORI treatment for route-level level-3 navigation under Sidebar v2.1.

## Visual contract

- full-width shell-surface header band for level-3 route navigation, a single bottom divider, no enclosing rounded rail or individual tab borders/shadows;
- Above-Hero peer navigation (`header=true` on either renderer) uses compact rounded controls, 44px minimum interaction height, existing Lucide icons, fixed medium-weight text to prevent width changes when switching routes, and a single soft Violet selected surface without an underline;
- Level-3 peers display only the icon and route name; no count, posture, status, or supplementary label. Inactive controls remain transparent with restrained hover. The existing badge tuple position is retained for compatibility but never rendered in header mode;
- local integrated workspace tabs retain their existing active underline, typography and optional badges;
- horizontal overflow on narrow viewports, natural labels, existing focus indicators and theme tokens;
- shared class macros own both the compact route header and existing local workspace treatment; no page-local tab geometry;
- query-backed HTMX variant and Styles 2–4 remain unchanged.

Minimal Focus Navigation refinement #5728 (2026-12-01) supersedes both the solid-Violet rail and the Notification Channels Hero-navigation pilot (#5735/#5737/#5738). The Hero is a page identity and operational posture component, not a route-navigation container. The earlier pilot slot and Hero-only tab surface have been retired. Layout-owned navigation and page-owned Notification Channels / Secrets & PKI Lifecycle use the shared `header_band_classes()` with `render_navigation(..., header=true)` to align with the navbar and the existing page padding. The band remains inside the existing scroll/HTMX boundary; flash messages retain their order and suppress negative top spacing when present. All Level-3 header consumers share the same compact visual treatment, independent of peer count; local client/server workspace consumers keep their existing geometry and badge hooks. Selected state and keyboard focus are distinct: selected uses the soft fill and focus-visible uses the existing inset ring.

## Do not use

Do not use Tab Style 1 to hide blockers, required fields, errors, primary flows, or content that is not a peer workspace section.

Do not create a new tab style only to change color, radius, or icon placement. A new style must represent a meaningfully different information architecture and must be registered in `TAB_STYLES.md`.

Report Storage (`overview`, `integrity`, `retention`) and Data Lifecycle (`policies`, `history`, `storage`) adopt page-owned server Minimal Focus navigation (#5818). Report Storage preserves its normal URL navigation. Data Lifecycle peer navigation replaces `#data-lifecycle-page` through HTMX so the selected peer and Hero refresh together; subordinate domain and history fragment targets remain unchanged.
