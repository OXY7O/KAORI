# KAORI Access Final Lock v1

Status: **FINAL LOCKED**

## Scope

Access Final Lock v1 covers:

- Access Overview;
- User Management;
- Identity Providers and LDAP Directory Provisioning;
- Roles & Access;
- Permission Catalog;
- Activity Audit.

Runtime ownership remains explicit: `app/access/users` owns account lifecycle, `app/access/identity_providers` owns provider administration, `app/access/authentication` owns authentication/session admission, `app/access/rbac` owns authorization policy, `app/access/activity_audit` owns the Activity Audit workspace, and `app/platform_operations/notifications` owns its shared operational evidence store/query kernel. `app/access` is the control-plane composition owner.

## Locked security boundaries

1. Access Overview is read-only and permission-aware.
2. Roles require `roles.view` for reads and `roles.manage` for mutations; protected default roles remain code-owned. Custom-role writes use row locking plus a role-version token.
3. Permission Catalog is read-only under `roles.view`; HTTP GET paths never seed or converge RBAC state.
4. User Management uses explicit `users.*` permissions, protects administrator-level accounts, and serializes last-active-super-admin disable/demotion/delete decisions.
5. Password replacement advances `User.auth_session_version`; existing sessions and remember cookies fail closed on the next request.
6. Remember Me transport lifetime remains bounded by the existing 1–30 day setting; actual admission is additionally capped by committed idle/absolute deadlines (#5282). Privileged Remember Me is denied; regular Remember Me is configurable.
7. Identity Provider reads, mutation, and directory projection use the dedicated `identity_providers.view/manage/provision` permission family; provider records keep secret values externalized and runtime validation remains on-demand.
8. Failed authentication attempts may remain linked to a target account for evidence, but never claim that target as the authenticated actor. Activity actor identity is snapshotted separately from the notification recipient.
9. Activity Audit requires `activity_audit.view` and remains read-only. Its default **Activity Register** tab reads hot PostgreSQL `notifications` evidence (including audit-only records), linking older verified evidence to Data Lifecycle archive history. A separate, source-permissioned **Administrative Evidence** tab can inspect explicitly allowlisted hot `AuditEvent` sources without combining rows, actor identity, counts or retention. Actor FK references in `AuditEvent` are not immutable snapshots, and their archive continuity is not implied. The system-wide read permission does not grant access to domain-owned `audit_events`, `tenant_audit_evidence` or JobExecution without source permissions. User deletion cannot cascade-delete Activity Register evidence.

## Locked presentation boundaries

- KAORI Violet and semantic token classes only; no raw palette/hex drift.
- Shared Hero, tables, labels, pagination, loading bar, framed tabs, detail modal, destructive confirmation, toast, and right-rail patterns remain canonical.
- Rows default to the shared 5/10/25/50 pagination contract where paginated registries apply.
- Visible labels remain Title Case; arbitrary typography and template-local inline UI debt are forbidden.
- **User Management UAT-1(4) copy (#2253):** remove redundant Display Name default and Assigned Role post-login helper lines while retaining role select/conditional admin-delegation safeguard; compact create-password and provider/authorization guides for the laptop side rail. RBAC, external credentials/JIT, minimum password length and last-active-Local-Super-Admin protections remain enforced in existing validation/server logic. Mobile natural wrapping; human acceptance pending.
- **Access UAT-1(4) modal chrome (#2261):** Permission/Role/Activity details already use the shared resource-detail header/footer authority. Only Access destructive confirmations opt into matching surface-card header/footer, top-right close control and scoped footer context; destructive action/Cancel semantics remain distinct. Body, width, data attributes and default shared behavior in other domains must remain untouched. Visual/keyboard human acceptance pending.
- **Superseding UAT-1(5) screenshot clarification (#2261):** the provided image shows the **Permission Detail header for `users.delete`** (`Delete Users`, `Canonical`, description and Access/key/delegation badges), not a destructive User deletion prompt. Use its *structure* as the Access modal header authority: icon, title + applicable semantic status, description, then source-backed metadata badges; Role/Activity detail reorders their existing fields to match, while Access-only destructive confirmation uses a truthful `Confirmation Required` warning badge and scope/action metadata. The shared Resource Detail footer remains authoritative because the screenshot does **not** depict any footer. Preserve each modal's body/width, close/confirm semantics, RBAC and non-Access default style. Browser/keyboard/human UAT pending.
- **UAT-1(3) #1335:** Identity Governance descriptions should remain concise on 14-inch laptop layouts with sidebar open, while preserving provider, adapter, secret, projection and KAORI authorization boundaries. Do not force single-line display through nowrap or clipping; mobile and zoom may wrap.
- **Access UAT-1(2) layout refinement (#2257):** Access Overview `Access Boundaries` uses the existing external `section_intro.render` heading/description above an accessible `operational_section.shell_classes()` boundary-card shell, paralleling Roles' Authorization Flow section. No duplicated card-internal heading; permission-scoped boundary cards, statuses, conditional display, and responsive grid remain unchanged.
- **User Lifecycle & Administrative Controls UAT-1(1) (#2253):** the three existing form controls (Assigned Role, Active Account, protected Super Admin) share the established violet card header geometry with concise explanatory text below, never replacing their distinct source-backed role/select, activation or privileged eligibility semantics. The conditional Super Admin unavailable state remains explicit; last-active-local-Super-Admin and self-edit safeguards stay authoritative. No new UI primitive or role permission path.
- **Access UAT-1(1) result badges (#2252):** Permission Registry, Role Coverage and Administrative Source Evidence share the existing `table_label.result_count` badge immediately beside their card header titles. The count is derived from current filtered registry or evidence pagination; the other header actions remain right-aligned. The count-free navigation decision in #1247 remains in force. **Semantic tab indicators (#5718, 2026-12-01):** supersede only the blanket unbadged navigation rule. Existing framed/integrated tab badges may express unfiltered committed posture, configured policy mode, or explicit evidence ownership; never duplicate filtered counts, imply live health or merge independent source scopes. Provider Registry and Permission Registry reuse their existing posture labels. Directory Provisioning uses Registered/Not Configured for source registration presence only. Authentication Security indicates distinct MFA, Bot and Login Protection modes (unknown stays Unknown); Overview and Session Security remain unbadged. Activity Register uses Committed and the permission-gated Administrative Evidence uses Source-owned as evidence boundary labels, not availability claims. Role Coverage remains unbadged; Users/Roles retain their single registry surfaces. Preserve existing navigation, HTMX, authorization and responsive behavior; actual Visual QA pending.
- **Identity Provider form surface refinement (#5270, 2026-11-28):** all eight shared Add/Edit Provider section headers use the theme-owned `bg-surface-card` surface (white in light mode, existing dark card color in dark mode), matching the canonical operational card header. LDAP / Active Directory, Google OpenID Connect and GitHub OAuth choices share neutral card surfaces with equal-height layout and aligned adapter captions; selection retains the existing Violet border, Selected badge and native keyboard-focus/radio behavior. Preserve body callouts, contextual guidance, provider-specific fields and admission/validation behavior.
- **Access Overview KPI compact label (#5249, 2026-11-28):** In the three-column User Management metric strip, display `Super Admins` with the full source-owned `Local Super Admins` semantic label retained in the native title and screen-reader text. The count still comes from `active_super_admins` (Local DB break-glass), while other KPI metrics keep identical visible/full names. Preserve mobile natural wrapping, no forced nowrap or clipping, and permission-scoped read-only source authority.
- **Access UAT-1(1) copy refinement (#2251, 2026-10-17):** responsive evidence, authorization and role helper descriptions use concise desktop-friendly statements without `nowrap`, clipping or hidden details. This supersedes previously locked *literal helper wording* only; the shared Role Detail `resource_sheet`/`inventory_section` layout, source-owned RBAC delegation, inactive-role fail-closed behavior, Notification-backed hot Activity Audit, verified Data Lifecycle archive, and Local Database Super Admin protections remain unchanged. Mobile/zoom copy may wrap naturally; visual acceptance is still pending.
- Permission detail uses the shared content-driven modal; dynamic Tailwind arbitrary-value classes must remain token-contiguous and are formatter-protected.
- Notification deck runtime behavior remains owned by syntax-checked `app/static/js/navbar.js`, not inline navbar JavaScript.

## Legacy cleanup

- `/settings/roles*` and `/settings/permissions` are retired.
- No Settings compatibility shim or role/permission wrapper may return.
- `role_access_tabs.js` remains removed.

## Release evidence

The permanent release guard is `scripts/verify_access_final_lock.py`, with contract coverage under `tests/contracts/access`, `tests/contracts/auth`, and the Activity Audit/Notification Center contracts.


Activity Audit administrative presentation uses existing framed workspace navigation and shared table registry behavior (full-width filters, Clear Filters, loading, Rows 5/10/25/50, numeric pagination, empty state), restricted to allowed hot AuditEvent sources and their existing domain permissions. This does not expand actor snapshots or archive authority.

- **User Detail UAT-1(6) (#2265):** Identity, Authentication and Authorization left-hand resource-sheet headings use the existing shared `inventory_section` badge below description on xl desktop (near title at smaller widths), bound respectively to identity-source label, credential owner and effective KAORI access status/tone. Do not invent static trust/permission status, change the fact grid, provider authority, lifecycle or mutation gates. Firefox L13 and responsive human UAT pending.
- **User Edit copy UAT-1(6) (#2253):** local password-hash/reset ownership remains in the canonical user identity read model; the credential boundary explanation stays informative (roughly two laptop lines), while the narrow violet Current Identity Source caption uses a separate one-line-friendly local label. Related User Registry summary/boundary and editable administrative steps 01–02 use balanced two-line copy. This does not change upstream provider authority, RBAC, password-reset service, lifecycle or URLs. No forced nowrap or clipping; actual Firefox Lenovo L13 line count and human acceptance pending.

## Access Overview Guide Placement (#4482, 2026-11-12)

The latest explicit operator Visual UAT supersedes older **per-table** Guide placement under #2885/#2888 and #2910/#2912. It does not change the canonical `docs/design/components/INFO_TIP.md` title-adjacent `variant='guide'` rule, popover/controller, accessibility or header-result-count patterns.

- **Activity Audit detail readability (#5296, 2026-11-28):** preserve the extracted modal title/close header and all four committed summary facts. The approved 2026-12-01 alignment refinement supersedes the target-wide header band: use the shared `summary_strip(layout='balanced', pinned=false, preview_index=1)` as the first scroll-body band, aligned with the evidence cards. Equal desktop columns, two tablet columns and one mobile column keep geometry independent of Target length. Only the summary Target value has a one-line visual preview; the same complete escaped value remains in the DOM and the untruncated Target Name row under Audit Context. Other values wrap naturally. No fixed header growth or global modal host change. The outcome-first section uses the same flat, full-width divided evidence rows as the Activity Audit detail family: Recorded Outcome and Impact preserve line breaks and natural wrapping, including unbroken URLs/identifiers. Recorded Outcome retains typographic emphasis rather than a nested card. Recorded Context uses shared stacked detail rows for any number of facts, preserving raw display values and supporting evidence without fixed empty columns. Warning/error semantics, conditional content and separate review guidance remain intact; success/info do not fabricate an attention section. This presentation refinement supersedes the previous nested neutral outcome surface (2026-12-01). Preserve outcome-first hierarchy, the two-column Audit Context, optional evidence disclosure, existing modal scroll/close, source permissions and redaction. No forced truncation or new shared component; actual desktop/mobile light/dark Visual UAT pending.
- **Activity Audit — superseding Visual UAT (#5266)**: posture shows the existing Notification-backed `summary.events_24h` Events · 24H metadata, not an aggregate across sources. The active **Activity Register** or **Administrative Source Evidence** owns a title Guide after its own filtered Results. Retain distinct immutable actor snapshots versus permission-scoped hot `AuditEvent` actor-FK references, source ownership and verified Data Lifecycle bundle-only archive boundaries.
- **Identity Providers — superseding Visual UAT (#5264, 2026-11-28)**: replace the posture Guide beside **Authentication Source Posture** with the canonical pluralized `summary.total` Provider metadata label, independent of registry filters. Place the existing provider Guide beside **Provider Registry**, immediately after filtered Results; the **Directory Provisioning** content header owns its contextual Guide. Exactly one Guide in the active workspace; framed tabs remain navigation-only. Use shared visible-overflow workspace/registry geometry and retain table horizontal scroll, HTMX, provider-owned credentials and identity, stored setup versus live availability, enabled authentication eligibility, committed identity links, delegated provisioning and KAORI role/account authorization.
- **Permission Catalog** and **Roles & Access — superseding Visual UAT (#5266)**: overview metadata uses `summary.canonical_permissions` and `summary.total_roles`; the **Permission Registry**, **Role Coverage**, and **Role Registry** headers own their Guide after filtered Results. Preserve role delegation, code-owned RBAC and inactive-role fail-closed semantics.
- **User Management — superseding Visual UAT (#5254, 2026-11-28)**: place the single shared Violet Guide beside **User Directory**, immediately after the filtered Results label in the registry title group; replace the former Guide in **Account & Identity Posture** with the canonical `table_label.metadata_label` showing the pluralized `summary.managed` Managed Account count (existing managed scope including deleted accounts, independent of registry filtering). Retain local/provider credential ownership, local authorization, protected Local DB Super Admin and inactive-on-restore semantics. The registry uses `table_primitives.block_classes(allow_overflow=true)` and its existing dedicated horizontal table scroll; preserve HTMX, filters and pagination.
- **Provider Registry expanded details**: reuse existing `detail_ui.inventory_section` status-badge contract on **Provider & Connection** and **Identity & Access**, driven by `row.configuration` and `row.state` labels and tones. No fabricated live connection, validation or identity-projection readiness.

Source-scoped result counts, framed tabs, RBAC, native GET/HTMX filters, Read Only/authorized actions, compact responsive geometry and shared Info Tip keyboard/touch focus remain unchanged. These source changes require exact-SHA DevContainer, accessibility, browser/light/dark Visual QA and human acceptance; holding branch integration is not official admission.

## Authentication Security extension (AUTH-UI-01 / #3138)

A bounded, read-only **Access → Authentication Security** workspace is added after Identity Providers without replacing the final-locked Access navigation, RBAC or UI primitives. It uses the existing KAORI Violet Hero, query-backed `workspace_tabs.render_query_tabs`, server-owned GET/HTMX partial, `identity_providers.view` read access, and standard tabs for Overview, Multi-Factor Authentication, Bot Protection and Session Security.

**Source-only readiness** is never misrepresented as enabled security posture: the MFA policy kernel (#3133) is not an enrolled/verified second-factor challenge; the Turnstile verification kernel (#3136) is not a registered provider instance or an enforced browser login challenge. No admin enable toggles, client secret handling, new login runtime, new RBAC permissions, or new provider catalog are activated through this read-only page.

Future MFA self-service belongs to Settings → Account & Authentication (#562/#3134); controlled provider instance and policy administration under this Access capability remain blocked by #3137 until admission and operator UAT. Preserve canonical responsive/light-dark/a11y/loading, scoped permission checks and progressive navigation.


## Superseding AUTH-UI security mutation scope (#3137)

The earlier AUTH-UI-01 read-only implementation checkpoint is superseded by
reviewable administration on the SAME canonical Access → Authentication
Security page. MFA policy and Bot Protection configuration belong here,
protected by existing `identity_providers.manage` server-side permission
checks, POST + CSRF, committed evidence and the same existing Violet/HTMX
workspace primitives. The default read view remains guarded by
`identity_providers.view`. Bot policy permits Disabled or Always after a
recent live provider verification, with no fabricated health status.
Never place provider verification secrets in HTML or audit.
Adaptive policy remains unavailable until committed risk evaluation exists.
Source changes require Dev Container Visual QA, negative authentication UAT,
human acceptance and existing Access/Settings Final Lock checks.


## Authentication Assurance Overview visual refinement (#3166)

The approved Access → Authentication Security surface retains the **existing** KAORI Hero, workspace tabs, permission guards and MFA/Turnstile/session policy owners. The former generic three-paragraph Overview is superseded by an operational information hierarchy: a source-owned **Authentication Assurance Posture** summary (MFA policy, Turnstile enforcement and generation-based sessions), three **Security Control Summaries** with workspace-tab links, and two **Operational Boundaries** areas explaining what Access governs versus Settings enrollment / Identity Providers.

Statuses MUST derive from committed KAORI MFA and Bot policies; provider adapter registration/configuration alone never proves live vendor health or a user's enrollment. No invented trend/chart/coverage metric or backend mutation is introduced by this visual change. Keep two Hero-context helper sentences compact enough for single-line desktop presentation, but allow natural wrapping on small viewports. Reuse existing Violet semantic colors, border/surface tokens, responsive grids and accessible route-backed links. Do not fork the shared Hero or card macros.

Acceptance requires Dev Container screenshot QA at desktop and mobile in light/dark mode, tab URL/HTMX/accessibility regression checks, exact source SHA, and human review. Official staging/main admission remains HOLD.

## Authentication Assurance Overview visual UAT follow-up (#3166)

Superseding Visual UAT #5266 moves the existing accessible Guide from each of the four assurance summaries into its owning `assurance.control_header` (Authentication Controls, MFA Policy & Enrollment, Turnstile Protection, Session Enforcement). The posture title uses canonical Violet metadata describing its actual control scope (Policy Controls, TOTP, Cloudflare Turnstile, Single Generation), not invented enrollment or device counts or provider health. Keep external plain headings, existing status indicators, metrics, policy and evidence boundaries. The control hub permits visible overflow for the shared popover.

The **Security Control Summaries** subtitle is removed while all three committed-state controls and existing tab destinations stay unchanged. **Operational Boundaries** now uses balanced, aligned three-row semantic content per column for governed Access controls and related Settings/Identity Provider/security workstream ownership. Preserve the visible scope labels; never move mandatory status/error information into a tooltip.

This change is presentation-only: no authentication admission, policy update, provider verification, database migration, permission or audit logic modification. Review at desktop/mobile and in both themes using the standard Info Tip controller, plus existing Access Final Lock, `djlint` and scoped pytest contracts.


## Authentication Security cards without redundant heading (#3166)

The Authentication Assurance Overview renders the three **MFA, Bot Protection and Session Security** control cards directly after the posture panel. The redundant visible `Security Control Summaries` heading is intentionally omitted at the operator's UAT request. The containing `section` retains an accessible `aria-label="Authentication security controls"` and existing card-level titles, state-derived labels, and navigation. Other workspace tabs, policy controls, and session enforcement remain unchanged. Validate in the normal light/dark and responsive Visual QA workflow.


## Authentication Security sidebar active-state correction (#3181)

Access → Authentication Security is a canonical Level-2 Access capability, not Access → Overview. The shared server-side resolver `app/common/workspace_navigation.py` maps the whole `access.authentication_security.` blueprint endpoint namespace to `authentication_security`, including its Overview/MFA/Bot Protection/Session Security GET view and policy/testing POST routes. Only this Level-2 sidebar child receives the active state for these endpoints; the individual page tabs remain page-owned detail navigation, not a third sidebar level.

Preserve Sidebar Navigation Standard v2.2, permission-aware disclosure, and the existing breadcrumb ownership. Avoid client-side highlight overrides or duplicating active-state logic in the page template. No authentication security runtime/policy/database change is part of this correction.


## MFA policy administration tab review layout (#3189)

`Access → Authentication Security → Multi-Factor Authentication` is a scoped **policy administration** surface; `Settings → Account & Authentication → MFA` remains the user's own TOTP enrollment/recovery surface. This follows the approved KAORI Violet/shared `info_tip.render(variant='guide')`, semantic status labels, responsive grid/card and single `Access` sidebar ownership.

The MFA tab presents a committed policy value (Disabled, Optional, Required Privileged, Required All), method capability (TOTP and single-use recovery), and impact (login/Remember Me generation revocation). It provides one permission-protected `save_mfa_policy` POST with existing CSRF and acknowledgment fields. No new permission taxonomy, authentication route, secret display, adoption estimate, or second policy store is permitted. A viewer has read-only explanatory content; an authorized manager can propose a new mode. Required modes are guarded by the approved enrolled Local Database Super Admin recovery check. A successful policy change invalidates previously issued sessions, including the administrator's current session.

Functional UAT includes live TOTP enrollment in Settings, Disabled/Optional/Required policy transitions, two-browser and recovery-code negatives, accurate Activity Audit and fresh-login issuance. Record exact-SHA automated checks, light/dark/mobile/keyboard Visual QA, and Human Acceptance separately before official admission.


## MFA policy impact and enforcement panel alignment (#3189 UAT follow-up)

The existing Access → Authentication Security → MFA tab uses KAORI's established
warning semantic color tokens (`border-status-warning-border`,
`bg-status-warning-soft`, `text-status-warning-text`) for the
**Change Impact** notice. Keep the copy a single concise sentence:
"Policy changes revoke all sessions; required modes need an enrolled Local Super Admin."
The notice must remain visible beside the existing mandatory acknowledgement;
do not obscure revocation/recovery requirements behind a tooltip.

The **Policy Configuration** and **Enforcement Modes** panels share the
same stretch-aligned grid row at `xl` widths. The left form retains its
authorized/CSRF-protected behavior, while the right policy-mode list grows to
fill the available height with evenly spaced entries. Mobile/smaller
breakpoints stack naturally without fixed heights or horizontal overflow.
No new component, permission, schema, or authentication enforcement
behavior was introduced by this UI adjustment.

The final visual QA checks both columns have aligned top and bottom
edges, warning tone is legible in light/dark mode, the impact sentence
fits naturally at normal desktop widths, and keyboard focus plus Save,
acknowledgement, and Guide remain functional.


## MFA Assurance Policy iconography refinement (#3189 UAT feedback)

The MFA policy administration tab follows the same KAORI Violet iconography
hierarchy already used in the Access workspace. The three committed-state
summary tiles have distinct, **decorative** Lucide cues: shield-check for
Current Policy, key-round for Verification Method, and log-out with the
existing warning-semantic soft surface for Session Impact.

The four enforcement-mode rows use shield-off (Disabled), shield-plus
(Optional), shield-alert (Required Privileged), and shield-check
(Required All); the actual current mode is still determined by
`mfa_policy_mode` and its existing visible text/badge, never icon color alone.
No duplicated text source, new taxonomy, status calculation, or invented
enrollment metrics. Decorative icons must have `aria-hidden="true"`.

Account Enrollment & Recovery retains **personal** enrollment ownership in
Settings and adds compact Authenticator App and Recovery Codes descriptors;
neither is an administrative secret viewer nor a new factor provider.
Keep the existing policy form, acknowledgement, recovery guard, Guide,
session revocation, responsive matched-height panels and light/dark
semantic tokens unchanged. Confirm visual rhythm on narrow screens before
Human Acceptance.

## Bot Protection assurance workspace — approved Visual UAT layout (#3299, 2026-10-26)

**Compact footer refinement (#5274, 2026-11-28):** Activation & Safety uses `Verify provider and independent admin recovery first.` for a one-line desktop target. Existing Guide and posture preserve the distinction between stored configuration and provider availability, and the enable step retains independent administrator recovery and fresh proof requirements. Allow natural wrapping at narrow widths; no font, layout or enforcement changes.

The user-approved Bot Protection presentation uses the existing Authentication Security **Overview and MFA Policy** grammar, replacing the former monolithic `Verification Adapters` form without changing the external provider or security engine. Keep shared Hero/tabs, canonical Info Tip Guide, committed-state status badge and three status tiles: **Protection Mode** (Disabled/Always), **Verification Adapter** (admitted Cloudflare Turnstile), and **Provider Configuration** (Configured only if site key, hostname and encrypted secret are all present). Configuration is not a provider-health claim; do not derive a Ready/Healthy badge from `bot_tested_at` without the authoritative freshness/matching check.

Below the posture summary use the same **`xl:grid-cols-5` 3/2 equal-height action/context layout** used by MFA: left **Protection Configuration** contains the existing manager-owned POST form (real `Disabled` / `Always` select, two responsive site-key/hostname controls, one write-only verification secret, fail-closed impact notice, explicit impact acknowledgement and Save); right **Activation & Safety** explains **Configure Provider → Test Verification → Enable Protection** as a non-interactive ordered guide. The only live test control is the existing `test_bot_provider` POST with `cf-turnstile` widget; it appears only for manager permission and a fully saved configuration. Viewers see committed posture and read-only guidance, not a disabled fake action.

**No new provider dropdown, Adaptive mode, suspicious-activity toggle, browser QR scanner, switch control, runtime readiness inference, or new component.** The illustrative design's Enabled badge/toggle does not supersede the committed policy or the available server modes. The existing Siteverify kernel remains authoritative: one-use verified token, `login` action/hostname binding, proof for the unchanged configuration within one hour, default Disabled, server fail-closed on rejection/unavailability, encrypted secret, sanitized audit and protected recovery operations. Error feedback remains on the current server endpoint; not a new client-only save or test state.

Desktop 1440/1280/1159, tablet 768, mobile 390/360, both light/dark, keyboard focus and contrast must be visually verified without horizontal overflow; meaningful configured/unconfigured and manager/read-only states must be examined. Use existing `ruff`, `djlint`, `pytest`, Access Final Lock, sidebar, Visual QA, DAST/security and human acceptance. Source checks alone do not establish safe provider activation. Official admission remains HOLD.

## Authentication Security — Role Registry Overview parity across four tabs (#3305, 2026-10-26)

The operator approved extending the existing Role Registry Overview **presentation grammar** (see `app/templates/access/roles/index.html`) to the four Authentication Security tabs immediately beneath the tab navigation. This is a UI baseline override of the prior three-tile Overview/MFA/Bot summaries and the free-form Session Security description; it is **not** a new set of metrics, evidence engines or provider capabilities.

`app/templates/access/authentication_security/partials/_assurance_summary.html` mirrors the approved Role structure, shared within Authentication Security only: one bordered rounded header with icon, title, compact description, scope metadata and accurate status indicator; its paired internal control header owns the existing **Guide** info tip (#5266); **four** separated responsive posture metrics (`md:grid-cols-2 xl:grid-cols-4`); **four** compact boundary cards below on a subtle surface (2×2 on medium and a single horizontal row on wide displays). All tabs use this **same macro** and existing KAORI Violet semantic classes, rather than duplicating a new card design in each tab. Each metric is source-backed, descriptive text is naturally wrapped, and both sections stack on mobile without invented truncation.

Authoritative per-tab contents:
- **Overview:** committed MFA policy, bot enforcement, saved provider configuration (which never implies provider health), and session-generation behavior; four concise second-factor/provider/revocation/audit boundaries.
- **Multi-Factor Authentication:** current MFA policy, existing TOTP + one-use recovery method, session revocation on policy change, and personal self-service enrollment ownership; four governance cards for factor ownership/policy/one-use recovery/session revocation. No enrolled-account count.
- **Bot Protection:** Disabled or Always, admitted Cloudflare Turnstile adapter, configuration completeness and only **recorded/not recorded** provider-test evidence; four cards for fail closed/one-use proof/one-hour matching-proof requirement/independent recovery. `bot_tested_at` cannot be shown as live readiness or provider health, and no Adaptive choice is offered.
- **Session Security:** single active login generation, provider-disable revocation, older Remember Me generation rejection, and **Not Qualified** idle/absolute timeout status; four boundaries for server admission/provider lifecycle/non-secret audit correlation/no active-device inventory. Do not invent device counts.

Retain the existing Overview navigation/actions, MFA policy form + session-impact acknowledgment, Bot Protection manager-gated configuration + live test form and external authority, self-service links, Session Security source constraints, RBAC/CSRF, current authentication routing/audit and no-store secret handling. The new summary is a read-only projection of source/committed KAORI state; other detail panels continue directly beneath it.

Quality gates: focused `ruff check`, `ruff format --check`, `djlint --check` on updated template/macro, `pytest` Access Authentication Security UI & provider contracts, existing Access Final Lock/sidebar verification, light/dark/responsive Visual QA and Human Acceptance. Any inherited formatter discrepancies must be disclosed rather than masked as PASS. Official Developer Check/Full Admission and staging/main promotion remain on HOLD.

## Authentication Security framed submenu below Hero (#3316, superseded by #5718, 2026-12-01)

The operator approved Ansible / Kubespray Integration detail as the Access tab visual reference. The five server-owned sections (Overview, Multi-Factor Authentication, Bot Protection, Login Protection, Session Security) now use existing **Tab Style 2 framed server navigation** `components/framed_workspace_tabs.html::render_navigation()` immediately below the Hero, within the same `#authentication-security-page` replacement boundary. The previous above-Hero integrated Style 1 placement is historical.

The server framed variant matches the Integration client variant's compact badge geometry, Violet active badge and neutral inactive badge. Preserve real URLs, `aria-current="page"`, progressive link fallback, existing HTMX outerHTML/history and inherited hx-sync. Server tuples use `(key,label,icon,href,badge)`. No Alpine migration, new style or duplicate tab bar.

## Authentication Security — Flat under-Hero workspace and concise governance copy (#3323, 2026-10-26; placement updated #5718)

The approved page retains self-contained assurance and control cards without a redundant enclosing white padded workspace. The current hierarchy is **Hero → framed submenu → self-contained Role Registry-style assurance summary → existing per-tab controls**. The submenu has its own bounded frame; content cards retain their existing spacing, borders, accessibility and controls. Keep source-backed policy modes, permissions, CSRF, provider authority, auditing and fail-closed policy. Full and HTMX navigation, history, responsive, light/dark and keyboard UAT remain required before Human Acceptance. Official admission remains HOLD.

In the Overview's four small governance tiles, copy must be succinct enough for a **single line at the reviewed desktop width**: Provider Authority → **“Cloudflare validates Turnstile.”**, Session Revocation → **“New logins revoke old sessions.”**, and Committed Evidence → **“Audit tracks policy and logins.”**. Their headers/qualifiers preserve the external-provider, generation-revocation, and audit semantics. Retain normal wrapping at smaller widths, browser zoom and larger fonts: **no forced `whitespace-nowrap`, ellipsis, overflow clipping, tiny fonts or truncated tooltip-dependent meaning**. This copy change does not alter policy or audit events.

This micro-refinement follows the existing Role Registry Overview pattern in #3305 and the approved framed nav in #5718 (superseding #3316 placement). It must be applied to all four tabs via the shared content wrapper. Preserve source-backed state, the original MFA/Bot forms, Turnstile admission, CSRF, permissions, committed evidence and HTMX navigation. Human Visual QA remains mandatory before admission.

## Authentication Security Overview — unified control areas and boundaries (#3332, 2026-10-26)

Latest user-approved **Overview-only** refinement groups the three detailed Authentication Security control cards (Multi-Factor Authentication, Bot Protection, Session Security) and the existing **Operational Boundaries** ownership mapping inside **one cohesive white semantic card**. This supersedes only the former *separate* detailed-control section and separately bordered Operational Boundaries section in Overview. It **does not** reintroduce the disallowed page-wide outer white `Authentication Security Workspace` wrapper removed in #3323, and the Role Registry-style **Authentication Assurance Posture** above remains a separate card.

The new single Overview group uses the existing KAORI Violet components/tokens: an icon-led header with **Authentication Security Control Areas** and short text **“Review authentication controls and ownership boundaries in one workspace.”**, a responsive grid of the three unchanged control cards/Review links, and a lower **Operational Boundaries** subsection divided by one subtle horizontal rule. Governed Here/Managed Elsewhere remain two responsive semantic columns on the original subtle divider background. Do not add an additional independently bordered Operational Boundaries card within the common group, new tabs or status/evidence metrics.

All original MFA policy, Bot Protection, session generation, external Cloudflare Siteverify authority, provider setup, one-time recovery, RBAC, CSRF, login audit, no-store, HTMX/browser history and fail-closed enforcement remain unaffected. Viewports 1440/1280/1024/768/390/360, light/dark/zoom/keyboard and no clipping require actual Human UAT. The existing QA controls remain authoritative; no custom or suppressed formatting gate.

## Authentication Security Overview — external section intro and harmonized Operational Boundaries (#3338, 2026-10-26)

The approved 26 October 2026 review of #3332 updates **only** the presentation placement and visual rhythm of the Authentication Security Overview detail area. The title and supporting description are now a **standalone section intro ABOVE** the unified bordered control box, aligned with KAORI's established Access section-header pattern. Heading: **Authentication Security Control Areas**. Description: **“Review authentication controls, ownership boundaries, and related access workspaces.”** The intro icon, title and text are not duplicated inside the box. The unified control box is associated with the external heading through `aria-labelledby`.

The upper body of the box remains the existing responsive 3-card grid with unchanged MFA, Bot Protection and Session Security status, details, and Review actions. Its **Operational Boundaries** subsection is visually subordinate instead of a separate full-bleed, internally bordered table: a single subtle divider and semantic soft surface, a short icon-led heading and description **“Where security controls are governed and related account services are managed.”**, then **two equal, softly separated bordered cards**, Governed Here and Managed Elsewhere. Reuse KAORI Violet tokens (`bg-surface-hover`, `bg-surface-card`, `border-outline-default`, `rounded-xl`) and the existing two-column responsive grid; preserve native lists and original ownership text. Stack on mobile, no overflow, no CSS/JS addition.

The four-metric/four-governance **Authentication Assurance Posture** remains separate above this section; the outer Authentication Security page stays **flat**, with framed submenu below Hero. The old #3332 header-inside-card and white ownership column arrangement is superseded only here. No change to factors, provider authority, session admission, committed evidence, RBAC, CSRF, external Siteverify, audit or mutation routes. HTML/template contracts, light/dark/responsive/keyboard Visual QA and explicit Human Acceptance are required; do not treat source inspection as runtime verification.

## Authentication Security Overview icon-free intro and unified MFA control area (#3344, 2026-10-26)

The operator approved two refinements to the latest Authentication Security Access UI. The external `Authentication Security Control Areas` heading used by Overview is **plain text and subtitle**, without the leading decorative `layout-grid` icon or its colored badge. It retains its `aria-labelledby` link to the current unified Overview box and leaves all three controls and two Operational Boundaries cards intact.

The **Multi-Factor Authentication** tab follows the already approved single-section grammar below the separate `MFA Assurance Policy` posture summary. A text-only external section intro labeled **Multi-Factor Authentication Controls** with subtitle **“Manage MFA enforcement, recovery boundaries, and personal enrollment in one workspace.”** precedes one shared rounded KAORI Violet container. Its upper padded body keeps the unchanged **Policy Configuration** (3/5) and **Enforcement Modes** (2/5) responsive panels, equal-height desktop layout and real current-mode indicator. Its lower **Account Enrollment & Recovery** subsection is now **inside** the same common bordered section, separated by a subtle top border and `bg-surface-hover`, with an icon-led explanatory heading and one smaller bordered inner row containing the native Authenticator App / Recovery Codes badges and the real Open My MFA Settings link.

Keep the exact currently implemented MFA policy form, manager/view-only branch, `mfa_mode`, `acknowledge_policy_impact=yes`, CSRF, four actual server policy modes, backend revocation and recovery requirements. Do **not** introduce any illustrated/mock policy input name or client-side security behavior. Enrollment/recovery remains user-owned in Settings and no raw secrets are displayed. The other Bot/Session tabs, Route-backed framed submenu below Hero, flat page-level workspace, source-backed KAORI summary and original Overview control/boundary cards remain unchanged. Use existing Violet colors, breakpoints and components only; mobile wrapping, light/dark, accessibility and explicit visual/Human UAT required.

Authority progression: approved Access Design Lock → #3338 merged Overview external-header design → #3344 specific icon removal and MFA detail consolidation. Official Developer Check/Full Admission/staging/main remains on HOLD pending QA.

## Compact MFA/Bot governance hints and balanced Bot activation panel (#3350, 2026-10-26)

Authentication Security UAT requested **complete one-line descriptions at the reviewed desktop width** for the highlighted MFA Assurance Policy and Bot Protection governance/ownership cues. Keep the shared Role Registry-style 4-metric/4-boundary component, Violet tokens, normal typography and natural wrapping on smaller widths or zoom, with no `whitespace-nowrap`, ellipsis, tooltip-only meaning or clipping.

Scoped committed copy:
- MFA Factor Ownership metric: **“Users keep their own recovery codes.”**
- MFA Factor Enrollment governance: **“Admins cannot retrieve MFA secrets.”**
- MFA Policy Transition governance: **“Policy changes revoke prior sessions.”**
- Bot Challenge Boundary: **“Failed verification blocks sign-in.”**
- Bot One-Use Proof: **“Cloudflare verifies one-use tokens.”**
- Bot Activation Evidence: **“Always requires fresh proof.”**
- Bot Recovery Access: **“Confirm recovery before enabling.”**

These are UI summaries, not new policy states: personal factor ownership, revocation of previously issued generations/Remember Me, server-side one-use Cloudflare Siteverify, recent proof (within one hour for unchanged configuration), and independent admin recovery remain governed by the original security implementation and detailed guidance.

Remove two redundant *inline-only* helper paragraphs in Bot Protection's Protection Configuration: the adaptive-mode deferral note below the mode picker and the encryption/audit note below Verification Secret. Do not remove the actual encryption, audit, single-provider allowed modes, password field, `Change Impact`, independent recovery acknowledgement, or documentation of these guarantees.

For Bot **Activation & Safety**, reuse the existing right-hand 3-step panel and ordered layout beside Protection Configuration. Each stage is vertically balanced with an inset semantic surface containing factual actionable context: **Configuration prerequisites** (site key, hostname, encrypted secret; saved configuration ≠ provider health), **One-use verification** (Cloudflare Siteverify and proof refresh on config changes), **Activation safeguards** (independent recovery and fail-closed rejection). The live Turnstile verification test, provider prerequisite gate, recorded evidence caveat and bottom security footer remain intact. No provider healthy/readiness signal is added. Use existing `bg-surface-subtle` and `border-outline-subtle`, and let the layout stretch/stack responsively.

This refinement follows approved Authentication Security foundation #3138, framed submenu, unified MFA control workspace #3344 and existing Bot Protection UAT authority. Verify contract/formatter tests, visual symmetry, mobile/light-dark and negative security conditions before Human Acceptance.

## Authentication Security Bot Protection — external intro and unified controls hub (#3356, 2026-10-26)

The latest approved Authentication Security UAT aligns the **Bot Protection** controls with the established external-title Overview and MFA layout, without reintroducing the deprecated page-wide white workspace wrapper. After the separate Role Registry-style **Bot Protection** committed posture summary, show a **plain text-only** section intro *outside/above* a single bordered control hub: **Bot Protection Controls** and **“Configure Cloudflare Turnstile, verify the provider, and review activation safeguards in one workspace.”** There must be no decorative icon or colored badge in this *section intro*; icons within existing form/step panels and shared posture summary are preserved.

Use a single `rounded-2xl border border-outline-default bg-surface-card shadow-sm` control hub referenced by the external `h2` via `aria-labelledby`. Its standard `p-4 lg:p-5` body holds the original responsive 3:2 grid with its *two balanced bordered inner panels* **Protection Configuration** (left) and **Activation & Safety** (right). These are internal functional panels, not independent page-level cards. Preserve the original server-owned fields `bot_mode`, `provider_key=cloudflare_turnstile`, `site_key`, `hostname`, `secret_key`, CSRF and `acknowledge_bot_impact=yes`, manager/read-only branches, no Adaptive enforcement option, error/warning and encrypted credential non-disclosure.

The Activation & Safety ordered three-stage content and companion quiet context in #3350 remains unchanged, including the conditional real Turnstile Siteverify test and the footer about provider non-readiness and independent recovery. External Cloudflare continues authoritative; saved config is not health; a fresh one-hour successful test of unchanged configuration and independent recovery remain prerequisites before Always enforcement. On small screens the grid stacks. Reuse existing Violet tokens and shared components, with no new stylesheet, frontend script, source metric, provider state or auth mutation. Browser responsive/light-dark/zoom/keyboard, formatter and security UAT require actual evidence before Human Acceptance. This section is the later narrow authority for Bot detail layout, preserving Access Design Lock and earlier #3350 semantics.

## Authentication Security — consistent inner control-hub headers across all tabs (#3366, 2026-10-26)

Per operator UAT, every **Authentication Security** detail hub below a separate, plain-text external section heading now uses the exact **Role Registry / Authentication Assurance Posture** internal card-header grammar (icon tile, heading, brief description and a committed-state status indicator aligned right). Use the shared **`assurance.control_header`** macro in the existing `_assurance_summary.html`, not four divergent copied headers. It mirrors the existing `assurance.render` header's Violet tokens, responsive row/stack, typography, border-bottom, and `table_label.status_indicator_label`. The external introductory `h2` remains unmodified and **icon-free**, with its existing `aria-labelledby` relationship to the main bounded hub. The inner heading is a subordinate `h3` with a distinct ID, not a second `h2`, and icons are decorative.

The four controls are grounded as follows:
- **Overview**: internal **Authentication Controls** header / **Controls Enabled** if either committed MFA or Bot policy is active, otherwise **Optional Controls Disabled**. The existing three detailed control cards plus harmonized Governed Here / Managed Elsewhere Operational Boundaries remain under this header; do not add a second outer page-level shell.
- **MFA**: **MFA Policy & Enrollment**, **Policy Active** or **Disabled** from committed `mfa_policy_mode`; existing server-protected Policy Configuration and Enforcement Modes, plus personal Account Enrollment & Recovery, remain untouched.
- **Bot**: **Turnstile Protection**, **Enforced** or **Disabled** from committed `bot_mode`; existing configuration, Cloudflare Siteverify conditional test, evidence requirements and Activation & Safety steps remain untouched. No provider health or readiness status is inferred.
- **Session**: unlike the first three tabs, the original page had **no separate detail hub** below the four-metric/four-boundary assurance summary. Add a **read-only** external **Session Security Controls** intro and a matching internal **Session Enforcement** header with the existing **Generation Active** qualifier. The two bounded detail cards restate only confirmed generation admission, revocation on new login / provider disablement and Remember Me invalidation, versus **not-qualified idle/absolute timeouts** and **no device/remote session inventory**. This is not a provider engine, device registry, new session metric or session mutation.

The assurance summaries remain four across the page's four mutually exclusive tabs, and all normal workspace rendering continues to consume KAORI committed state. No authorization, CSRF, routes, identities, audit, provider control or session semantics change. Verify role scopes, light/dark/360–1440 widths, 200% zoom, screen reader heading order/ARIA and real provider negative paths as relevant. Dev Container lint/formatter and browser Human Acceptance are necessary before official admission.

## Bot Activation & Safety — balanced single-level step cards (#3372, 2026-10-26)

The operator's latest Bot Protection UAT screenshot identifies excessive *nested* bordered hint surfaces in the three-stage **Activation & Safety** right-hand panel. Preserve the approved single Bot control hub and 3/2 desktop `Protection Configuration` + `Activation & Safety` layout, its inner header, and left-side server-owned form. **Replace only** the three extra hint boxes with a *single understated card per ordered step*, each showing a numbered circular marker, one action line, and one short subordinate factual note inside the same surface. Reuse `rounded-xl border border-outline-subtle bg-surface-subtle p-4`, `flex-1` and natural wrapping; no CSS/JS or new shared design pattern.

The agreed three steps are **Configure Provider** (save site key/hostname/encrypted secret while Disabled), **Test Verification** (fresh one-use Cloudflare Siteverify token, repeat after any configuration change), and **Enable Protection** (Always requires successful unchanged-configuration proof within one hour and independently confirmed administrator recovery). Prefer one compact sentence and one muted note per stage rather than repetitive nested "Configuration prerequisites", "One-use verification" and "Activation safeguards" cards. The existing persistent footer is the single consolidated caveat for *saved configuration ≠ provider availability* and *approved independent recovery*. Do not infer ready/healthy status, or remove the conditional real Cloudflare Turnstile test form, CSRF, test evidence refresh statement, credential masking, RBAC or fail-closed behavior. If the test widget appears, step 2 may grow naturally without overlapping steps or footer. On narrower widths the right panel stacks under the form; do not use fixed heights, clipping or ellipses.

QA reporting under this scoped workstream additionally corrects 3 **stale Overview contract expectations**, not any production UI: use the existing canonical `workspace_tabs.render_navigation` API, retain the currently committed provider non-availability statement, and assert the accessible heading semantics in the shared `assurance.render` macro rather than expecting the literal generated `aria-labelledby` inside the page Jinja source. A one-blank-line correction in `_assurance_summary.html` follows the operator's existing djlint diff. `djlint` against the larger `_page_content.html` must still pass under the existing formatter for final admission, and required operator Dev Container, visual, accessibility and security UAT remain outstanding.

## Session Security policy governance — approved lifecycle workstream (#5280 / #5282 / #5283, 2026-11-28)

This supersedes the previous read-only **Not Qualified** idle/absolute timeout presentation, including the Session statements under #3305 and #3380 below. Preserve the Violet Hero, shared assurance summary and internal control header. The Session Security tab projects committed policy values: single generation, privileged and ordinary idle/absolute limits, and regular-only Remember Me. The manager-only configuration form and read-only viewer projection use the existing 3/2 control-hub layout, shared labels and explicit session-revocation acknowledgement. Device inventory and remote termination remain outside scope. A shared authenticated-shell native warning dialog uses server-provided deadlines, deliberate activity and passive status checks; Continue extends idle only, never absolute age. Runtime and human UAT must qualify the implemented controls before official admission.

## Bot verification helper and Session enforcement visual grammar (#3380, 2026-10-26)

The Authentication Security UAT refinement continues the approved Violet design, committed Session generation authority, and unified four-tab assurance/control header grammar without introducing any session management engine. In **Bot Protection → Activation & Safety**, the unconfigured-manager-only helper “Save complete provider configuration to make testing available.” is deliberately omitted: the adjacent **Test Verification** stage already explains the activation prerequisite and the user screenshot identifies the extra helper as visual clutter. Keep the conditional real Cloudflare Siteverify challenge form, managed permission gate, CSRF and verification/recovery safety unchanged. A non-managing viewer still sees **Provider verification requires manage permission.** Provider health must not be inferred from saved credentials.

Within the **Session Security** `assurance.render` summary, concise desktop-safe detail strings replace three wrapping source strings (no nowrap, ellipsis or truncation): **Provider disablement revokes sessions.**, **Timeout enforcement is not qualified.**, **Requests check committed generation.** The existing values, status indicators, detail counts, taxonomy and generation semantics stay unchanged.

The Session **Session Enforcement** hub becomes a deliberately *read-only operational boundary comparison*, rather than two plain unordered-text blocks. Reuse the existing one-hub wrapper, external icon-free intro and `assurance.control_header`. Under it, equal-width desktop panels stack on mobile: **Governed in Access** has a semantic `Enforced` status and exactly three functional checks (**Admission Gate**, **Session Revocation**, **Remember Me**) with check icons, clear labels and action outcomes; **Outside Current Scope** has neutral `Not Qualified` status and three explicit unqualified areas (**Idle Timeout**, **Absolute Timeout**, **Device / Remote Sessions**) with neutral help icons and strict evidence boundaries. Use existing `table_label.status_indicator_label`, Violet surface/border tokens, dividers, aria-labelledby, natural text wrap, and not a new API, control, indicator or backend capability. Do not claim active sessions, per-device presence, idle/absolute expiry enforcement, provider health, or a remote session registry. The actual login-generation and provider disablement mechanism remains authoritative; the UI describes committed known behavior only.

The four global assurance summaries and internal headers remain unchanged in count. No data migration, backend route, permission, CSRF/session or security mutation is introduced. Reviewer acceptance must include desktop/mobile/light/dark/zoom and manager/view-only contexts, plus the previously open djlint formatter gate.


## Login Protection control area (#4015 / #5326)

The original AL-03 placement retained four tabs and a Login Protection form in Bot Protection. **Superseded by operator approval #5452 (2026-11-28):** Authentication Security now uses five tabs (Overview, Multi-Factor Authentication, Bot Protection, Login Protection, Session Security), with shared framed below-Hero navigation and a read-only Overview link to the dedicated Login Protection tab. Bot Protection retains only its provider controls. Use shared assurance header, semantic labels, Violet action button, normal responsive wrapping and standard toast. User Management exposes permission-scoped local lock state and a governed unlock action in its existing detail sheet, distinct from account lifecycle. Both mutation forms require explicit strong local assurance and no HTMX history capture of sensitive inputs. UI review and acceptance remain pending; no new design system. The dedicated tab uses the existing four-metric/four-boundary assurance summary, external text heading and shared control header/Guide, policy configuration at left and enforcement/recovery at right. Preserve all activation gates and local step-up inputs; POST feedback returns to the dedicated tab. Historical four-tab references describe prior checkpoints, not current authority.


### Login Protection — Enforcement & Recovery visual refinement (#5452, 2026-11-28)

Operator UAT feedback: right panel was sparse beside the policy form. Preserve the responsive 3:2 equal-height grid and existing panel header. Group the right body into three compact single-level semantic cards: Threshold Summary, Applies To and Recovery Boundary. Use existing Violet tokens, concise icon-led rows and natural wrapping. Thresholds describe qualifying local password failures; Monitor Only observes, Enforced applies gates. Local Super Admin is excluded from durable lockout, not request limits; existing sessions and external credential authority are unchanged. Recovery remains automatic expiry or authorized unlock in Access → Users; independent recovery requires qualification. No extra mutation control, invented readiness status or left-form change.

### Activity Audit registry consolidation (#5533/#5534, 2026-11-29)

Both independent registers reuse the canonical server-backed table registry filter, clear and footer controls and clamped pagination (default 5; 5/10/25/50). Activity Register search is literal and bounded to 120 characters; stable created_at/id ordering remains. Native GET/noscript Apply Filters and Apply Rows are supported on both registers. Full administrative page loads only the Notification-backed overview plus permitted administrative records. Historical admin_scope/admin_page links and separate endpoint remain intentional compatibility paths pending consumer retirement evidence. No source union, evidence mutation or permission expansion. Review cross-tab synchronization, actual SQL, browser/accessibility, automated gates and Human Acceptance before official admission.

## Access Overview — balanced workspace cards (#5722, 2026-12-01)

Operator-approved compact six-workspace composition supersedes the previous five-card count-dependent grid: one/two/three equal columns on mobile/tablet/desktop, no workspace numbering, no widened partial-scope cards, existing shared Hero, operational section, status and CTA components. Use sidebar names and three source-owned metrics with natural wrapping; retain meaningful supporting evidence, highlight nonzero Activity Register attention without redefining availability. Authentication Security is included after Identity Providers only under the existing `identity_providers.view` gate. Its domain-owned committed policy-mode projection is shared with its own assurance overview; optional disabled controls are not failures and unknown modes remain unknown. No provider requests or credentials in the Access Overview summary. Preserve the existing two Hero metrics and aggregate severity precedence. Keep the four permission-scoped Access Boundaries with their source statuses and use icons instead of numbering. Actual responsive light/dark and Human Acceptance remain pending before official admission.

**Workspace card alignment follow-up (#5722, 2026-12-01):** Compact Activity Audit description and Activity Register 24h supporting copy, and permission mapping/unassigned-contract counts, to fit a single sentence on the reviewed desktop width. Preserve Notification-backed source separation, time scope, dynamic counts and drift-review guidance. The five content tracks (header, description, metrics, supporting evidence, CTA) share row heights through responsive native grid/subgrid at tablet/desktop widths; mobile retains natural stacking. Do not distribute spare height into individual descriptions or truncate evidence. Longer states, narrow viewports and zoom may wrap without shifting peer metric/CTA tracks. Exact browser geometry and frontend build remain required before visual acceptance.
