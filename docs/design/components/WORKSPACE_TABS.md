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

The owning page supplies `activeTab`, `setTab()`, and `moveTab()` state and renders panels with matching IDs.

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
- compact top-rounded controls, 44px minimum interaction height, existing Lucide icons and `text-sm font-semibold` labels;
- soft Violet active surface and foreground with thin Violet underline; transparent inactive controls and restrained hover;
- horizontal overflow on narrow viewports, natural labels, existing focus indicators and theme tokens;
- client and server renderers reuse one set of class macros; no page-local tab geometry;
- query-backed HTMX variant and Styles 2–4 remain unchanged.

Visual UAT refinement #5728 (2026-12-01) supersedes the solid-Violet rail in #5729, not the route/section hierarchy. Layout-owned navigation and page-owned Secrets & PKI Lifecycle use the shared `header_band_classes()` with `render_navigation(..., header=true)` to align with the navbar and the existing page padding. The band remains inside the existing scroll/HTMX boundary; flash messages retain their order and suppress negative top spacing when present. Other client/server consumers inherit the flat visual tokens without changing their DOM ownership or placement.

## Do not use

Do not use Tab Style 1 to hide blockers, required fields, errors, primary flows, or content that is not a peer workspace section.

Do not create a new tab style only to change color, radius, or icon placement. A new style must represent a meaningfully different information architecture and must be registered in `TAB_STYLES.md`.

## Hero surface mode — Notification Channels pilot (#5728)

The latest operator-approved visual refinement places the existing server-owned peer tabs in the shared Hero footer on Notification Channels. Use `render_navigation(..., hero=true)` within `page_hero.navigation_footer()`: a translucent selected control with a light outline, transparent light-text inactive controls, visible white keyboard focus and the existing 44px target/overflow. The Soft Glass footer uses a subtle 5% white overlay and 15% white separator; selected controls use a 16% dark tint and 30% white outline, with 95% inactive foreground and dark hover tint. Preserve full-strength keyboard focus and use dark translucent badges for readable text. These shared navigation-only tokens do not affect Hero panels, chips, CTAs or non-Hero tabs. Active navigation remains distinct from the white primary Hero CTA. Route tuples, aria-current, IDs, badges, fallback links and HTMX targets remain unchanged. Hero and tabs are in the same existing replacement boundary. This is an opt-in surface treatment within Style 1, not another tab style. The prior header band remains the default for other consumers pending visual acceptance; no automatic route migration is implied.
