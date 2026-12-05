# KAORI Tab Style 2 — Framed Workspace Tabs

## Registered Name

- Review name: **Tab Style 2 — Framed Workspace Tabs**
- Semantic key: `framed-workspace-v2`
- Shared owner: `components/framed_workspace_tabs.html`
- Reference implementations: Kubernetes Integration detail and Integration Overview

## Purpose

Use this style when several peer operational domains belong to one parent workspace and the parent surface must remain visually explicit. The tab strip is framed by the parent card and each active tab connects directly to the content surface below it.

Typical uses:

- configuration, validation, runtime, and lifecycle domains for one integration;
- provider catalog, runtime overview, and domain coverage inside one integration portfolio;
- workspaces where compact semantic badges help identify environment, readiness, runtime posture, or scope.

## Contract

- the parent page owns one rounded workspace shell;
- the shared component owns the raised tab geometry and top surface;
- the active tab uses a white connected surface with Violet text;
- inactive tabs remain neutral and do not use full-box accent colors;
- each tab has `role="tab"`, `aria-controls`, `aria-selected`, and roving `tabindex`;
- Left/Right/Home/End keyboard navigation is provided by the owning Alpine controller;
- each panel uses the matching `role="tabpanel"` and `aria-labelledby`;
- state is URL-backed so refresh, browser history, and shared links preserve the active domain;
- optional compact badges may show environment, readiness, runtime posture, target count, or scope count;
- client badge IDs follow `<prefix>-<key>-tab-badge` so HTMX OOB updates remain provider-neutral; server navigation retains `<prefix>-<key>-nav-badge` and server-owned refresh.
- client and server framed variants share compact badge geometry (`min-h-6`, `px-2`, rounded border, semibold text), active Violet/soft and inactive neutral/card tones; server links retain `aria-current`, normal href navigation and HTMX rather than Alpine tab semantics.
- Access uses these framed variants for its existing multi-section workspaces; Authentication Security places its framed navigation below Hero while keeping the previously accepted flat assurance/control cards. Access semantic indicators remain count-free per #5718.

## Adapter ownership

Domain adapters may provide a stable semantic API around this component, but they must delegate the tab bar itself to this owner.

The Integration provider landing adapter `components/integration_workspace_tabs.html` is the reference adapter contract:

- it owns the fixed `Integration Coverage` and `Connection Registry` view semantics;
- it owns provider prefix/label construction and panel composition;
- its outer card uses `operational_section_card.shell_classes()` so standard surface-shell geometry remains canonical;
- selected state is provided through the shared `integrationWorkspaceTabs(...)` controller;
- it calls `framed_workspace_tabs.render(...)` for the complete tab bar;
- it must not duplicate `role="tablist"`, tab-button markup, badge geometry, or keyboard bindings.

See `REUSABLE_COMPONENT_OWNERSHIP.md` for the global adapter rule.

## Usage Boundary

Use Tab Style 2 when a visible parent workspace shell is part of the information architecture. Use Tab Style 1 when peer navigation should attach through only a divider without a framed parent card.

Do not use Tab Style 2 for two or three local visualization modes. Those use Tab Style 3 — Compact Segmented Tabs.


## Responsive overflow contract

- horizontal overflow belongs to the shared framed navigation container, never to the page;
- the shared navigation exposes horizontal overflow only when tab width requires it; it does not depend on a separate vertical-overflow utility;
- active tabs must not use negative vertical offsets such as `-mb-px`, because those offsets can make the horizontal scroller acquire a native vertical scrollbar on Chromium/Windows;
- the inner tab row keeps max-content width with a full-width minimum and owns the bottom divider; active-tab surface and border treatment provide the connected visual without leaving the scroll box;
- provider/page adapters must not add page-local overflow wrappers around the shared tab owner;
- keyboard focus remains visible through the existing inset focus treatment while the tab strip stays locally scrollable.
