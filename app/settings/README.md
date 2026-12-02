# Settings Domain

Settings v1 is final-locked. General Settings and Account & Authentication are release baselines; future changes require targeted regression evidence rather than presentation redesign.


## Settings Overview decision

Settings does **not** have a dedicated Overview page in the current release. The category owns only two top-level workspaces: General Settings and Account & Authentication. Adding an Overview now would introduce an extra navigation step without a distinct cross-settings posture or lifecycle. `/settings/` therefore remains the canonical entry to General Settings.

Create a Settings Overview only when at least three independently owned Settings workspaces exist, or when KAORI has a cross-settings posture that cannot be represented faithfully inside General or Account. Do not create an Overview merely to mirror the sidebar.

## Loading and action feedback contract

- General and Account tab switches use `components/workspace_tabs.html::render_query_tabs` as the shared query-backed HTMX tab authority. **No page/tab loading bar** is allowed under #2225; the operator-approved #5490 Personal Event History registry is the sole local exception.
- Each page retains its own existing `htmx-indicator sr-only` live `role=status` / `aria-live=polite` region for screen-reader pending feedback; Tab and mutation `hx-indicator` bindings target this nonvisual region. Personal history registry requests target their own shared loading bar. Settings save/password actions use their existing shared primary action-button pending state, field validation and operational toast. Do not reintroduce visible bars elsewhere in Settings.
- Successful preference and credential mutations use the shared operational toast.
- User-triggered save/password failures also return a canonical toast; field-level validation remains inline so the operator can correct the form without losing context.
- Automatic browser-timezone synchronization is intentionally silent because it is background preference convergence, not a user-triggered CRUD action.
- The authenticated `POST /settings/general/browser-timezone` JSON sync is a separate
  account-preference mutation. It requires the current session's Flask-WTF CSRF
  token in `X-CSRFToken` (from the shared app layout and
  `js/user_timezone_sync.js`). Missing or invalid tokens return HTTP 400
  `invalid_csrf` **without** changing `User.timezone`. Valid automatic sync
  remains silent and respects canonical UTC data and operational schedules.
  This boundary is independent of the Time Zone/Regional Format forms' CSRF
  validation.
- User-clicked **Detect Again** reads the browser timezone locally and displays the shared Operational Toast: detected/unchanged result (8-second success) or unavailable result (persistent error). A failed re-detection retains the previous valid browser timezone; all result copy clarifies that no preference was saved. The toast reuses the canonical global stack and lifecycle, including keyboard/a11y semantics; normal page-load detection stays silent.
- Browser re-detection does not POST, persist Activity Audit evidence, create Notification Deck items, or affect the explicit Save Time Zone action. Saved user preference changes remain auditable through the existing `user_preference` `AUDIT_ONLY` record.
- Settings must not introduce page-local loading-bar heights or page-local toast implementations.

## General Settings

`/settings/general` is a per-user workspace available to every authenticated KAORI account. It uses query-backed HTMX tabs so Time Zone, Regional Format, System Information, and Compatibility Versions switch inside `#general-settings-page` without a full-page reload. Normal links remain the progressive-enhancement fallback.

Current tabs:

- `time-locale`: automatic browser timezone or a fixed IANA timezone.
- `regional-format`: regional locale, date format, and 12/24-hour time format.
- `system-information`: safe KAORI release identity, curated release highlights, and the capabilities shipped with the deployed version.
- `compatibility-versions`: minimum compatible and recommended Kubernetes, Metrics Source provider, Alertmanager, and qualified MinIO baselines derived from canonical integration/provider compatibility contracts.

The former standalone `/settings/time-locale` and `/settings/system-info` pages have been removed. General Settings is the canonical location for personal presentation preferences and safe release information.

### General Settings presentation contract

- Keep the shared KAORI Violet page hero and use its right-side context panel for current preference or safe system metadata, not duplicate actions.
- Time Zone uses one full-width workspace: Selection Mode → Browser Detection / Manual Time Zone → inline Preference Scope & Boundary → Effective Time Zone → Save.
- Regional Format uses one full-width workspace: Format Controls → Current Presentation Preview → inline Preference Scope & Boundary → Effective Format → Save.
- Time Zone and Regional Format both embed presentation scope and operational boundaries inside their own workspace. Neither tab uses the shared right-side preference context. Preference UI must never imply that canonical UTC data, schedules, interface language, or external systems are mutated.
- System Information and Compatibility Versions are unified full-width read-only workspaces. Release governance, information boundaries, matrix-reading guidance, and compatibility policy live inline in the active workspace; do not restore dedicated right-side context boxes.
- System Information stays release-led without nested equal-weight cards: runtime APP_VERSION and environment anchor a single calm identity/provenance region. Missing APP_BUILD_SHA/APP_BUILD_DATE are marked `Not supplied` (unknown, not operational failure); supplied values do not imply verified artifact lineage. Three short curated product themes use divided columns, and release governance/information boundary remain inline divided reference columns. Curated capability groups are not live provider-readiness checks; the native accordion retains `bg-surface-hover` open/focus states. Reuse semantic labels and never introduce hardcoded palette or presentation-only routes.
- Keep long capability catalogs expandable. Read-only Settings reference tabs use one calm full-width workspace; System Information is release-led while Compatibility Versions is registry-detail, avoiding repeated equal-weight cards and wide fixed six-column matrices.
- Compatibility Versions uses a compact annual policy summary and **server-side Integration Registry + selected qualification detail**. Search by product, contract, capability or qualified version; filter by Current-included vs Extended-only KAORI support; paginate products and per-product qualification rows at 5 each. The existing `settings.general` GET route serves ordinary full-page navigation and `HX-Target: compatibility-registry` serves bounded HTMX partial updates, with push-url, existing loading indicator, and progressive fallback. The selected detail preserves canonical version bands, preferred release, stable contract, KAORI support, upstream lifecycle, policy window and distinct live readiness authority. Policy Boundary and four-step reading guide are in a native keyboard-operable disclosure. This is a read-only projection over committed source-controlled compatibility definitions, not a provider-instance readiness dashboard; no provider live fetch is introduced.
- Compatibility Versions keeps server-side Registry + Detail on the existing authenticated Settings GET route. Search debounces through HTMX (450ms), support filtering applies on selection, and the server replaces only `#compatibility-registry-results` so the focused filter controls stay mounted. Normal GET and a noscript submit remain available; Conditional shared Clear Filters in the Integration list header uses the full Settings partial to clear form values. Filter, selection, pagination and clear share the stable General workspace synchronization target. Product and qualification windows reuse the canonical pagination kernel (fixed five each), and controls reuse shared filter and navigation primitives. The five default product rows fit within a 33rem capped, keyboard-scrollable catalog (scrolling only if the rows genuinely exceed the cap), with pagination outside the scroller. The active integration uses one stable violet edge; hover alone never mimics selection. The selected product detail uses one neutral evidence grid for qualified range, stable contract, KAORI support badge and independent upstream lifecycle; a restrained readiness note and compact qualification list avoid repeated decorated cards, repeated badges and unnecessary row markers. Policy Boundary uses native details with a four-step numbered reading guide. No change to source-controlled provider contracts, `system.view`, or live-readiness semantics.

## Save and notification contract

- General tab navigation and the timezone/regional-format forms use HTMX and replace the General Settings workspace without a full-page reload.
- Successful saves persist a `user_preference` Activity Audit record for the authenticated user.
- Preference saves use the shared KAORI operational result toast and do not use Flask flash messages.
- Preference audit events use `AUDIT_ONLY`, so routine preference changes do not create unread Notification Center items.
- HTMX responses trigger `kaori:general-settings-saved`; `kaori:notifications-changed` is emitted only when a delivery policy actually creates a visible Notification Center item.
- Normal form POST and redirect remain as progressive-enhancement fallback when HTMX is unavailable.

## Time presentation contract

- Operational timestamps remain canonical UTC values in PostgreSQL and normalized stores.
- Every authenticated user owns a timezone and regional presentation preference.
- Automatic timezone mode synchronizes the browser IANA timezone through `settings.sync_browser_timezone` when the application opens.
- Server-rendered timestamps must use the Jinja filters `user_datetime`, `user_date`, or `user_time`; templates must not call `strftime()` directly.
- Relative ages such as `3h`, `12d`, and certificate days remaining are timezone independent.
- Explicit execution timezones remain authoritative for report schedules and external systems. A display preference must not rewrite schedule definitions, Kubernetes timestamps, Metrics Source data, LDAP data, or OAuth provider clocks.

## System Information contract

- `VERSION` is the source-controlled current product version line used by README/development defaults; it is not runtime evidence for a specific RC.
- `APP_VERSION` is the canonical deployed application version and is injected from the governed release identity; prereleases therefore retain the exact `-rc.N` suffix.
- `APP_BUILD_SHA` and `APP_BUILD_DATE` are optional immutable build metadata.
- `APP_ENV` is displayed as runtime mode, not the configured deployment environment. Development, Staging and Production are deployment environments; staging can use production runtime settings. Do not infer deployment target or acceptance from this label.
- `CHANGELOG.md` is the canonical operator-facing release-history source; System Information remains a safe runtime summary rather than a duplicate changelog.
- `docs/releases/KAORI_2_3_0.md` is an immutable historical release record and does not define the current product version line.
- Follow `docs/deployment/RELEASE_GOVERNANCE.md` for version bumps, tags, immutable image identity, and release approval.
- System Information and Compatibility Versions require `system.view` and expose only safe product metadata.
- Never expose credentials, secret environment-variable values, database URLs, provider endpoints, Redis details, Kubernetes credentials, or internal service addresses.
- The capability catalog describes features shipped in the release; it does not imply that every provider is configured or that every user has RBAC access.
- Compatibility Versions distinguishes the oldest profile-backed runtime from the recommended baseline for new deployments. Version matching never replaces live API, metric, label, query-evidence, or RBAC validation.
- Compatibility labels describe KAORI application policy and must not be presented as the upstream product support or end-of-life calendar.

## Adding future General tabs

1. Add a stable tab key in `settings.general`.
2. Add a dedicated partial under `app/templates/settings/general/partials/`.
3. Store long-lived per-user preferences on the centralized `User` model in `app/models/`.
4. Add an Alembic migration and normalized validation helpers when persistence changes.
5. Explain the preference scope and operational boundary in the active workspace; use a side context panel only when it improves the information hierarchy.

## Account & Authentication contract

`/settings/account` is organized into `profile`, `activity`, `credentials`, and `mfa` query-backed HTMX tabs. Tab navigation replaces `#account-authentication-page` without a full-page reload, updates the browser URL, and preserves normal-link fallback.

### Account & Authentication presentation contract

- Use the same simple tab contract as General Settings; do not reintroduce page-local tab runtimes or count/status badges into the tab labels.
- Keep the Hero focused on a compact posture summary: Account Posture, Authentication Evidence, and Credential Posture.
- Profile stays full-width and read-only. Identity ownership, role/lifecycle posture, personal presentation, Last Verified Sign-In, and the access boundary belong in the active profile workspace.
- Profile badges project committed identity state (`Local Identity`, linked external identity, or recorded link/provider warning) rather than claiming a live provider-health check; local Identity Source label is not duplicated. Assigned RBAC Role is distinct from the independently gated Super Admin tier. Credential ownership wording and locale/time-zone chips remain context-only.
- Last Verified Sign-In is a saved successful-authentication snapshot, not live network telemetry. The authentication-source label is normalized for Local Database and `last_login_ip` is displayed as Recorded Request IP with explicit trusted-proxy/container-network caveat. The profile does not change `ProxyFix` or the stored source IP.
- Authentication Activity stays full-width and uses the shared KAORI table and status-label primitives with the Authentication Evidence caveat in the existing Guide. Avoid hand-built status badges.
- Its summary counts are scoped to the displayed page (up to the selected Rows value of committed authentication and personal password-change events), after filters, not all-time or time-window security totals. Failed Sign-Ins is neutral when zero; a nonzero sample shows critical failure evidence without claiming an incident.
- Self-service failed-event copy is deliberately generic rather than exposing audit reason metadata or assuming bad credentials. Recorded IP is the audit-captured request address and can represent a trusted proxy/container hop; it is not proof of the user's device address or location. Safe browser/device labels may appear when already present in committed event metadata. Authorized users can drill into Activity Audit for richer evidence.
- Authentication Activity is event-first: a compact, divider-based Event Summary (not three elevated metric cards) yields primary hierarchy to Personal Event History on the shared table, with standard Rows 5/10/25/50 (default 5) and a horizontal-scroll affordance on narrow screens. Failed sign-ins receive a critical status only when observed; a zero count is plain neutral text. Successful sign-ins use Success and sign-outs use the neutral-violet Recorded label without changing persisted audit status. Authentication Evidence guidance remains in the Guide; no redundant table footer note.
- Credential Management keeps the action workspace on the left and one security context panel on the right at wide breakpoints; columns share natural header/body tracks and equal bottom insets at XL, stacking below XL (#5477). Local Database retains its governed password form, safety tips and session/audit flow. LDAP/SSO accounts reuse the same guidance hierarchy with provider-owned recovery instructions, no editable password fields, duplicate owner register, inferred recovery URL or KAORI reset action. The right panel alone summarizes owner/recovery and KAORI role/lifecycle; only KAORI-observed sign-ins (not external password resets) are represented as its audit evidence.
- Do not restore the retired `_profile_information.html` or `_activity_information.html` side-context partials. Their canonical evidence now lives inline in the active Profile and Authentication Activity workspaces.

Local Database password changes use HTMX and replace `#account-authentication-page` without a full-page reload. The canonical Local Database password policy is a unique passphrase of at least 12 characters (maximum 1024), with a bounded case-insensitive list of known default/common values rejected, including values meeting the minimum length. The form guidance uses the same validator's length flags. This list is not comprehensive compromised-password screening. The credential replacement, exact-generation rotation and success audit are staged in one database transaction. Browser continuity is bound to that transaction's issued generation; idle/absolute age is not reset. A successful password change:

- creates a personal `account_security` notification for the authenticated user;
- triggers `kaori:notifications-changed` only when the persistent account-security notification is visible;
- returns the shared KAORI Violet operational result toast through an out-of-band HTMX swap;
- does not render a duplicate inline success banner after the toast is emitted;
- excludes current and new password values from notification and audit metadata;
- advances `User.auth_session_version`, preserves the current browser session on the new generation, and revokes other authenticated sessions plus remembered sign-ins on their next request;
- clears the current browser's remember cookie so persistence must be re-established with the replacement password;
- keeps profile, role, lifecycle state, Super Admin tier, and external identity links unchanged.

Incorrect-current-password and current-password-reuse attempts are persisted as `AUDIT_ONLY` `account_security` failures without creating Notification Center unread items.

Normal POST and redirect remain available only as progressive-enhancement fallback when HTMX is unavailable.


## Data Lifecycle compatibility boundary

Data Lifecycle is no longer owned by Settings. The canonical operator workspace is **Platform Operations → Data Lifecycle** at `/platform-operations/data-lifecycle/`. `/settings/data-lifecycle/` remains redirect-only compatibility for existing bookmarks and stale links; no lifecycle mutation or presentation logic may return to `app/settings/data_lifecycle_compat.py`.

## Background Job Boundary

Automatic schedules and manual background-job controls are owned by `app.platform_operations.jobs` under **Platform Operations → Jobs & Executions → Job Configuration**. Settings must not introduce job-specific scheduler pages or direct Celery dispatch routes.

## Access ownership boundary

Roles & Access and Permission Catalog are owned exclusively by `app/access/` at `/access/roles/` and `/access/permissions/`. Settings contains no role/permission routes, templates, forms, redirect shims, or compatibility wrappers. Historical `/settings/roles*` and `/settings/permissions` URLs are intentionally retired; stale bookmarks must use the canonical Access routes.


### Effective Account security posture (#5323)

Profile projects current MFA policy and verified-factor enrollment flag, effective privileged/ordinary session deadlines, and policy-level Remember Me eligibility using the existing authentication policy kernels. It is read-only and does not prove the current browser passed MFA, that a persistent cookie exists, or that an external provider is healthy. Credential ownership remains in Identity Profile and Credential Management. No extra tab or active-device inventory. Activity reads only the current user ID, five combined authentication and self-service password-change records per page; known personal MFA and lockout events use allowlisted labels and are not counted as sign-ins. No global audit permission grant or administrative reason/credential payload. The activity query is only executed on Activity, the full factor projection only on MFA, and the minimal effective-policy projection only on Profile. Shared Hero identity context stays on every tab. Source qualification and exact-candidate UAT are pending; prior accepted presentation is not acceptance of the new candidate.

### Personal authentication history (#5490)

Existing authenticated Account GET, exact current-user scope, committed evidence only. Recorded Status and rolling 7/30-day or all-retained-time filters precede pagination; standard Rows 5/10/25/50 (default 5). Latest 1,000 matching retained records are available per filter, with an explicit cap indicator; count probe is limited to 1,001 matches and offset to 995. Stable newest-first timestamp/ID ordering, canonical pagination window, ordinary GET and canonical shared registry filter, Clear Filters, Rows, Previous/numeric/Next footer. Filter changes automatically request the existing Account workspace via HTMX, reset to page one, and preserve both selected values and Rows. Rows changes reset page one and retain filters. Clear Filters appears only when active, in the standard header action group, and preserves Rows. Registry requests use the shared header loading bar. Apply Filters and Apply Rows are native noscript fallbacks. The separate shared table block shows standard result count, cap disclosure, shared title cells and shared empty state; the footer shows the canonical displayed range. Offset pages are not a frozen evidence snapshot: concurrent events may shift boundaries. Summary and Hero count the displayed page, not all matching records. No arbitrary metadata search, global audit permission or provider request. Query performance and isolation require PostgreSQL qualification.

### Shared local password interaction (#5491)

Login and Local Database Account use the shared form-field password toggle and delegated controller. Each field is independently masked by default; confirmation feedback compares in-memory input values only and never replaces WTForms validation. Existing error associations, autocomplete, CSRF, credential ownership, session rotation and audit semantics remain authoritative. Local form opts out of HTMX history caching; no new persistence or external requests. Exact-candidate login/HTMX, no-JS and provider UAT remain pending.

### Timezone input and sync recovery (#5518)

The authenticated browser-timezone JSON endpoint rejects non-object or non-string payloads with `invalid_payload` (HTTP 400) after the existing CSRF check. The shared IANA kernel rejects invalid path-shaped names without raising. Automatic browser sync uses a document-scoped in-flight guard rather than persistent pending markers; a fresh navigation can recover from an interrupted request. Manual/automatic concurrent database update qualification remains open; no new ENV, migration, audit delivery, or display policy.

### General preference field consistency (#5519)

Regional form choices consume the common timezone kernel rather than duplicate option definitions. Time Zone mode/value and Regional Format controls associate server errors with their inputs via aria-invalid, aria-describedby and conditional alert containers. Existing saved preview, submit semantics, CSRF, layout and presentation-only preference boundary remain unchanged. Exact-candidate browser acceptance pending.

### System Information release reconciliation (#5520)

Review baseline: General audit at `d981f3b`; source `VERSION=0.3.0`, with [Release Governance](../../docs/deployment/RELEASE_GOVERNANCE.md), [Release Lifecycle](../../docs/releases/README.md) and root CHANGELOG as authority. The planned product line is not evidence of a published stable release. Runtime APP_VERSION and optional build metadata remain deployment-owned; supplied metadata alone is not artifact attestation.

The existing curated catalog is not a live feature inventory or complete release-specific change list. Identity & Access and Personal Workspace already cover authentication/authorization and personal preferences/history; the newer MFA/session and abuse-control work requires exact-candidate qualification before expanding release claims (Account proof budget #5505 remains draft). Object Storage, Artifact Registry, Source Control, Security and Operations Center are candidate review domains, not automatically approved shipped claims: this review has not established an accepted release lineage covering their additions. Retain existing catalog and read-only layout until the reviewed release-specific notes and accepted candidate establish which additions may be represented. Do not infer capability shipping from sidebar presence, source merge, version default, or provider qualification alone. No system.view, compatibility policy or runtime metadata change.

### Timezone length and lookup boundary (#5518)

The shared timezone kernel bounds normalized names to the existing 100-character account timezone column and handles filesystem lookup errors alongside invalid IANA keys. Invalid names remain rejected by preference writes and normalize to UTC only on the existing read fallback path. No schema or preference policy change. Exact-candidate runtime qualification remains pending.

### Concurrent timezone save candidate (#5518)

Candidate transaction change: both valid explicit timezone saves and potentially mutating automatic sync refresh the authenticated account's timezone mode/value with the same row lock. Automatic sync rechecks mode and value after refresh, and explicit save assigns the requested mode/value after refresh. No-op sync retains request-owned transaction cleanup. Before admission, qualify both transaction orderings with separate PostgreSQL connections and a stale authenticated principal, rollback/error cleanup, and concurrent regional preference changes. Mocked refresh tests are not concurrency evidence. Preserve existing CSRF, audit and notification boundaries.

### Authenticated Account proof-attempt budget (#5486)

Candidate: reuse the existing Flask-Limiter and AUTH_LOGIN_RATE_LIMIT for one aggregate authenticated-account POST budget, keyed by the admitted database account ID (independent of session generation, origin and action). Existing origin-based MFA replacement limit remains. GET and exact MFA cancellation actions are exempt from the new budget; cancellation still requires CSRF, fresh login and generation ownership. Invalid non-cancellation submissions consume budget. The new budget does not advance durable Login Protection lockout counters or change provider policy. HTTP 429 returns a contextual read-only recovery page, or an HTMX redirect to the relevant GET tab with transient warning feedback. No automatic replay, secret echo, persistent notification or new environment variable. The configured default is a candidate threshold, not a separately approved proof policy. The global RATELIMIT_ENABLED switch and storage URI remain authoritative; in-memory storage is per process. Shared Redis, storage failure, cross-instance isolation and recovery workflow require hosted qualification before activation. No full admission or deployment authorization is claimed.
