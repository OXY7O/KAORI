# KAORI Settings Lock v1

Status: **FINAL LOCKED**

## Scope

- General Settings
  - Time Zone
  - Regional Format
  - System Information
  - Compatibility Versions
- Account & Authentication
  - Account Profile & Access
  - Recent Authentication Activity
  - Credential Management

## Locked ownership

- General presentation preferences are per-user state; they never mutate canonical UTC data, schedules, Kubernetes, Prometheus, Alertmanager, or provider clocks.
- System Information and Compatibility Versions expose safe product/release metadata only and require `system.view`.
- Account credential changes are Local Database only; provider-managed credentials stay with the external identity provider.
- Successful local password replacement advances the authentication session generation, preserves the current browser, and revokes other sessions and remembered sign-ins.
- Authentication evidence remains audit-safe and never stores credential values.

## UI baseline

- KAORI Violet Hero and semantic tokens.
- General and Account use the same simple query-backed HTMX tab family, owned by `components/workspace_tabs.html::render_query_tabs`.
- The shared query-backed tab strip uses `bg-surface-hover` behind a selected `bg-surface-card` tab in both light/dark modes; this reuses the existing semantic surface palette, not a new Settings tab style.
- Shared Settings query-backed tablists retain horizontal scrolling for narrow viewports but must have no vertical overflow. Avoid a negative bottom margin on selected tabs: combined with `overflow-x-auto`, a 1px excess height can expose a phantom vertical scrollbar. Active tab surface, focus, ARIA and HTMX behavior remain unchanged.
- Time Zone and Regional Format keep their scope/data boundaries inline.
- Compatibility Versions UAT-1 policy disclosure refinement (#2242): keep the native accessible two-column Reading the Matrix / Policy Boundary reference, with four semantically matched equal-height desktop rows and aligned divider rules; use concise nontruncated descriptions, and natural stacked wrapping on mobile. This changes presentation only; annual lifecycle and provider qualification doctrine remain unchanged.
- Compatibility Versions uses the existing Settings GET + HTMX query-backed Registry + Detail pattern rather than a dense compatibility table: compact annual policy; server-side product search/filter and 5-item pagination; server-side 5-row qualification pagination; selected detail with stable contract, versions, upstream lifecycle, KAORI support and independent live-readiness authority; and a native Policy Boundary disclosure. Keep `system.view`, full GET fallback, query-state URLs, semantic surfaces and source-controlled provider definition authority. No live provider lookup is implied by the registry. The filter form uses debounced HTMX search and immediate support-select change without a visible Apply button, updating only the results partial (stable keyboard focus) with normal GET/noscript fallback. The registry list is capped at 33rem, allowing the default five products to remain visible before overflow; pagination stays outside that scroll region. Active selection uses one violet edge, while nonselected hover remains neutral. Qualification Detail uses a single readable metadata grid, separate KAORI/upstream semantics, a plain readiness boundary and compact version rows with no redundant nested cards; the native policy disclosure remains unchanged.
- General Settings UAT-1 desktop copy refinement (#2241): concise explanatory text in Time Zone scope, release themes, Information Boundary, capabilities, and Compatibility Versions reduces avoidable wrapping without truncation/nowrap. Small screens may wrap naturally. Provider lifecycle policy, compatibility bands, credentials, canonical UTC storage, and execution semantics remain authoritative and unchanged.
- System Information remains a release-led, read-only reference without repeated nested cards: prominent runtime version, explicitly unknown missing build metadata, short curated themes (not runtime readiness), paired inline governance/privacy reference columns, and the native accessible capability accordion with defined hover/open surfaces.
- General Settings Time Zone, Regional Format, System Information, and Integration Compatibility headings each use exactly one canonical title-adjacent `components/info_tip.html` Violet `Guide` (`variant='guide'`), with shared hover, focus, touch and viewport-clamped presentation. Guide content explains account presentation, read-only release boundaries, or source-qualified compatibility; do not introduce page-local tooltips or hide required security/error guidance.
- Account Profile & Access, Recent Authentication Activity, Credential Management, and Multi-Factor Authentication each own exactly one canonical title-adjacent Violet `Guide` using `components/info_tip.html` (`variant='guide'`). The Guides explain identity and access ownership, bounded personal authentication evidence, local/provider credential ownership and session effects, or authenticator policy respectively. Keep existing status labels, permission-scoped Activity Audit navigation, visible security guidance and all authentication actions unchanged; reuse the shared viewport-clamped hover/focus/touch controller.
- The System Information Release Focus and capability labels use concise, source-owned descriptions to fit normal desktop rows without truncation or forced nowrap: shared job/delivery/analytics evidence, TLS inventory/governance/bulk rotation/worker sync, and compact analytics tabs retaining canonical navigation. Narrow viewports may wrap naturally; release scope, provider authority, and capability details remain unchanged.
- Account Profile and Authentication Activity remain full-width.
- Account Profile posture visual refinement (#5470, UAT-2): group Access Posture and Personal Security Posture into two bordered card surfaces with muted icon-led headers and divided label/value rows. At XL widths both panels share four natural row tracks using CSS subgrid (header and three rows), so corresponding separators align even with wrapping content; below XL stack the panels at natural height. Place the browser verification caveat once below both panels, and present MFA policy and effective explanation as one wrapping paragraph. Preserve all committed values, caveats and semantic status indicators. The single Open General Settings navigation CTA uses canonical solid Violet action geometry (`components/action_button.html::classes('primary')`) and retains its normal GET Time & Locale destination. This is a presentation-only change; exact-candidate responsive, contrast and human acceptance evidence remains pending.
- Account Profile shows identity/link state rather than suggesting a live provider validation result; RBAC Role and Super Admin tier remain independent. Last Verified Sign-In records the canonical source and request IP with proxy caveat. Read-only identity and presentation settings retain a separate General Settings edit workflow.
- Recent Authentication Activity is event-first: a compact, divided inline summary scopes metrics to the displayed page of up to the selected Rows value of committed events, while the existing shared KAORI table remains primary. Conditional failure status, safe generic failure copy and proxy-dependent recorded IP evidence remain authoritative; the evidence caveat is in the existing Guide (superseding the prior inline footer in #5490). Sign-outs display Recorded rather than Sign-In Success without rewriting audit events. Session expiry is a separate warning outcome, never a failed sign-in. Unknown or other authentication events remain recorded and unclassified; historical title fallback recognizes only exact known producer titles. Summary and table share the same event classification; the four metric counts plus recognized security and unclassified counts reconcile to the displayed page. Last verified sign-in source is shown only from recorded historical evidence. No separate mobile controller or decorative metric cards. Recent Authentication Activity table order is Event → Source → Context → Result. Text-heavy Context (including browser/device evidence) stays left aligned; the trailing compact Result header and badge use the shared right-aligned cell variant. This supersedes the visually unbalanced Context-last arrangement without changing committed evidence or status semantics.
- Credential Management uses natural-content 7/5 action/context columns for both Local Database and external identities. Operator visual refinement (#5477): at XL, shared header/body row tracks align both header dividers and outer panel edges; the action footer and evidence footer anchor to equal bottom insets. Below XL, stack naturally without fixed heights. Preserve the single title-adjacent Guide, field geometry, semantic warning, feedback, and context hierarchy. Local accounts retain password form, policy, session rotation and audit semantics; LDAP/SSO use the same Violet guidance hierarchy without local edit/reset controls or invented provider recovery links. Show credential owner only in security context, preserve KAORI-owned role/lifecycle checks, and do not imply KAORI observes provider password resets; its authentication audit is limited to locally observed events.
- Shared table/status/operational-feedback primitives own reusable semantics.
- No page-local raw palette, arbitrary text sizes/tracking, `font-extrabold`, inline styles, or inline DOM handlers.

## Retired surfaces

The following pre-lock side-context partials must not return:

- `settings/general/partials/_impact_information.html`
- `settings/account/partials/_profile_information.html`
- `settings/account/partials/_activity_information.html`

Permanent enforcement: `scripts/verify_settings_final_lock.py`.

## Settings Overview decision

- No dedicated Settings Overview is shipped while Settings owns only General and Account.
- `/settings/` remains the General Settings entry point.
- Add an Overview only after Settings has at least three independently owned workspaces or a real cross-settings posture requiring composition.

## Loading and operational feedback

- **Superseding human UAT-1 / #2225 (2026-10-17): no visible loading/progress bar anywhere in Settings General or Account & Authentication, including content cards and tab boundaries.** The earlier #2237 content-card relocation and #1151 indicator placement are superseded for visual progress feedback. Preserve HTMX indicator IDs as nonvisual accessible `role=status` regions owned by the Settings page, plus existing submit-button pending states, operational toasts, inline validation, query-backed `hx-get`/`hx-target`/`hx-sync`/`hx-push-url`, and real href fallback. Do not revive `components/loading_bar.html::render` in General or other Account surfaces; the later operator-approved #5490 Personal Event History registry is the sole narrow exception (see header refinement below).
- User-triggered Settings mutations return the canonical operational toast for success and failure; field errors remain inline.
- Background browser-timezone convergence stays silent.
- Explicit **Detect Again** presents the canonical Operational Toast for detected/unchanged or failure outcomes, without persisting the local browser observation, producing an Activity Audit event, or creating a Notification Deck item. It does not replace **Save Time Zone**.
- Notification/Activity progress surfaces use one shared notification-progress geometry rather than page-local track heights.

## Planned MFA self-service placement (authority #562, AUTH-UI-01 / #3138)

After tested TOTP enrollment and verified factor persistence (#3134), a bounded Settings → Account & Authentication self-service tab will own MFA enrollment, recovery codes and state. It must reuse the current query-backed HTMX tabs and existing Settings Final Lock; it must not expose an admin-wide security policy or duplicate Identity Provider management. This note is future placement authority, **not** a claim that factor enrollment currently exists or is active.


## Superseding MFA self-service delivery (#3134)

Settings → Account & Authentication now includes an MFA tab for TOTP manual
setup, confirmation, one-time recovery-code display and authenticated
recovery regeneration. This uses the existing query-backed Settings tab
family and does not own global MFA or Bot Protection administration.
Factor security remains governed by the Access MFA policy and the
restricted post-primary challenge; UI availability does not imply that
every user's MFA policy is enabled. Do not disclose QR/manual secrets or
recovery codes in Activity Audit. Full browser acceptance pending.


## Personal MFA enrollment workspace visual refinement (#3228)

Settings → Account & Authentication → Multi-Factor Authentication reuses the
approved **Account Profile & Access** full-width header/status presentation and
**Credential Management** natural-height action/context composition. It does
not introduce a separate Settings page, another sidebar capability, a custom
form controller, or a new visual component family.

- A single **icon + title + canonical Info Tip Guide + state indicator** owns
  the MFA header. The three compact posture cards show the committed
  individual factor state, the Access-owned MFA policy, and actual remaining
  recovery-code count. Do not confuse `Factor Enrolled` with MFA policy
  enforcement or count all enrolled users.
- On unenrolled/pending accounts, the **left 7/12 action column** contains
  Step 01 (generate manual setup key) and Step 02 (verify six-digit TOTP); the
  **right 5/12 context column** describes the same three-step onboarding and
  primary-provider/KAORI authority boundary. On enrolled accounts the same
  action/context pattern hosts recovery-code regeneration and its warning.
  Panels naturally stack on narrow screens.
- Password controls are limited to `max-w-md`, enrollment TOTP confirmation
  to `max-w-[15rem]`, and recovery-code verification to `max-w-sm` with
  `w-full` inside each bounded container. Do not stretch six-digit controls
  to full desktop width, force nowrap, or invent a QR generator.
- The existing self-service server routes and form values (`begin`,
  `confirm`, `regenerate`, `current_password`, `verification_code`, CSRF)
  retain ownership; required `login_fresh()`, local-password and external
  provider guardrails are unchanged. Setup key and one-use recovery-code
  responses remain transient and marked `Cache-Control: no-store`.
- Use KAORI Violet semantic surfaces, shared `table_label` and title Guide,
  real Lucide icons with accessible text, visible validation feedback, light/
  dark themes and Settings Final Lock's **nonvisual** HTMX loading status.
  Do not introduce visible loading/progress bars.

Acceptance is scoped automated contract + Settings Final Lock, djlint, then
human screenshot UAT for not-enrolled/pending/enrolled/recovery views in
desktop/mobile and both themes. Human factor/challenge enrollment acceptance
remains separate; no migration or authentication backend change for this
redesign.


## Approved personal MFA visual mockup implementation (#3228)

The operator reviewed and approved the second MFA Settings mockup on 2026-10-25. It supersedes the previous flat enrollment layout while retaining the approved sibling Account components and Settings Final Lock. The design keeps one clear page title and canonical Guide, adds **decorative smartphone/shield icon geometry** to a Violet-soft header (not a functional QR code), and presents three icon-led state cards for actual factor enrollment, committed Access policy and recovery-code availability. Do not fabricate provider health, OTP coverage or a QR setup workflow.

Enrollment uses the established **7/5 natural-height Account action/context grid** with a numbered Step 01 (Generate Setup Key) and Step 02 (Verify Your Authenticator) on the left. The guide on the right now stretches alongside both steps rather than ending midway and leaving blank canvas. The six-digit confirmation stays **one semantic `verification_code` input**, with numeric keypad/autocomplete/pattern/length contracts and extra visual letterspacing instead of six new inputs or custom JavaScript. Existing max-width password/recovery controls and compact OTP control remain ergonomic. The footer is a subtle contextual **Security Information** surface, not a new global alert/toast.

The existing enrolled recovery-regeneration UI, sensitive one-time secret response, `Cache-Control: no-store`, CSRF, local-password/fresh sign-in checks, HTMX tabs and approved Settings loading behavior remain authoritative. Only account MFA presentation and focused visual contracts change; TOTP cryptographic representation hardening has its own security issue #3237. Accept by exact-SHA djlint/Ruff/pytest, desktop/mobile light/dark screenshots, keyboard/contrast review and human confirmation before any official admission.


## Personal MFA UAT visual correction — native Account surfaces (#3228)

Follow-up human review of the approved MFA mockup identified three presentation discrepancies. The personal MFA tab header must use `bg-surface-card` and the same modest icon/title/status arrangement as Credential Management; a tinted page-local hero and redundant decorative header icons are not part of the shared Account design pattern. The verification step already labels its six-digit code, so avoid a repeated explanatory line below the field. Use canonical `tracking-widest` rather than arbitrary `tracking-[...]`, which is forbidden by Settings Final Lock.

The right-hand enrollment help is **one native panel** with a concise "How to Activate MFA" heading, four relevant actions (generate manual setup key, add authenticator, verify the six digits, save one-time recovery codes), and one lightweight inline "Need help?" footer. Avoid an inner bordered/colored callout that makes the right column look like nested cards. The original shared 7/5 responsive action/context layout and mobile stacking remain intact.

UI changes do not modify the underlying password, fresh-authentication, CSRF, MFA factor state, generation, audit, provider credentials, or one-time-secret responses. The separate #3251 issue owns safe diagnostic feedback for Generate Setup Key failures; only human endpoint evidence can determine their original cause. Preserve the existing `Cache-Control: no-store` guarantee and never persist/display setup secrets outside the authorized one-time response.


## Personal MFA one-time provisioning and toast alignment (#3261)

Under Settings Final Lock, personal MFA enrollment feedback uses the same canonical top-right **Operational Toast** as Account Credential Management rather than a wide redundant inline status banner. Normal full-page POST uses the existing transient Operational Feedback queue; HTMX updates emit the same toast component using OOB insertion. Successful MFA factor mutations show Activity Audit correlation only when the existing service has committed the security event. Do not create duplicate security audits or notification-deck entries.

The one-time provisioning card shows **Scan QR Code** and **Manual Setup Key** side-by-side when there is a successful pending setup response, stacking on narrow screens. The QR is locally generated as PNG by the pinned vetted `qrcode` library; never call an external QR provider, persist the image or alter provider/capability ownership. QR does not require new JavaScript. The original single six-digit input remains the verifier; setup pending remains distinct from factor enabled. Preserve theme surfaces, responsive labels and no-store rendering.

The UAT-1 screenshot's prior inline info strip is retired. Report status/invalid input through Operational Toast, retain safe copy and labels in the provisioning card itself, and never make manual key unavailable when scanning fails.

## Approved MFA enrollment layout — guide first, paired steps (#3228, 2026-10-26)

The operator's latest accepted *design proposal* supersedes only the older
enrollment-specific 7/5 action/context presentation described in historical
sections above. Within Settings → Account & Authentication → Multi-Factor
Authentication, show committed Factor Status / Security Policy / Recovery Codes
cards, then a **full-width single How to Activate MFA guide** with four ordered
items in one horizontal row at wide desktop widths (2 columns on medium screens;
a readable single column on narrow mobile). Beneath the guide, Step 01
**Generate Setup Key** and Step 02 **Verify Your Authenticator** occupy **one
balanced two-column desktop row** and stack naturally on smaller viewports.
Cards must not stretch their inputs into unreadably wide fields.

The authorized one-time QR and manual setup key remain inside Step 01's
response-local warning surface. Step 02 keeps exactly one native six-digit
verification field; no custom segmented OTP control, fake copy button, or
new browser-side secret persistence. The shared Operational Toast and existing
committed Activity Audit semantics from #3261 remain unchanged. The enrolled
recovery-regeneration section retains its previously approved 7/5 layout.
Reuse KAORI Violet semantic surfaces; no new design tokens or component copies.
The mockup is presentation guidance, not proof of a completed browser UAT:
verify actual responsive 1440/1280/1024/768/390/360 viewport and light/dark
rendering, keyboard focus, success/failure states, and guarded MFA operations
against the exact UAT candidate before human acceptance. Never attach
screenshots containing live QR, seed or recovery codes.

## MFA enrollment copy and input alignment — UAT-2 correction (#3228, 2026-10-26)

Operator browser feedback on the **guide-above-forms, paired-Step 01/02** layout identifies two overflow-prone guide descriptions and inconsistent desktop enrollment input widths. Retain the already approved three summary cards, four-step single full-width guide, Step 01/02 side-by-side desktop geometry and mobile stacking. Guide step 1 reads **“Confirm your password or sign in again.”** and step 2 **“Scan QR or enter the setup key.”** These concise sentences are expected to fit as single lines on the reviewed desktop viewport, while still wrapping naturally when space is narrower; never force `whitespace-nowrap` or clipping.

In the two unenrolled/pending MFA cards, the **Current Password** and **Verification Code** inputs use the available width within each card (`w-full`, consistent 3rem control height), without modifying the separate **enrolled recovery regeneration** form's bounded fields. Keep all form names, `begin|confirm|regenerate` actions, CSRF, fresh sign-in, QR/manual secret one-time handling, native six-digit OTP, shared toast, auditing, and policy source of truth unchanged. The presentation is not accepted until exact SHA browser and test evidence exists.

## Enrolled MFA recovery workspace — symmetric inline regeneration (#3228, 2026-10-26)

The operator's latest approved *enrolled-state* mockup supersedes the older MFA recovery description requiring two vertically stacked bounded fields. The enrolled view retains the established 7/5 Account action/context desktop grid but both recovery panels stretch to the same height and align their heading, content and bottom edges. The left **Regenerate Recovery Codes** section contains one desktop row: Current Password for local identities, Authenticator or Recovery Code, and the canonical Regenerate action. Form controls and action share the bottom alignment; at narrower widths they stack without clipping. External provider-managed accounts do not show a local password input and use the resulting space for the code field. Never imply KAORI can validate a provider-owned password.

The former dead space below the left action row now contains an ordered, lightweight three-step **Verify your identity → Generate new codes → Save your new codes** guidance surface, reusing semantic KAORI Violet tokens rather than new styles or actions. The right **Recovery Security** panel uses three concise icon-led and vertically spaced statements: local password + authenticator/recovery code (or external fresh sign-in + code), unused recovery-code invalidation, and the requirement to securely save non-redisplayable replacement codes. Text should fit a single line where the desktop card permits, but may wrap normally on narrow screens; never set forced nowrap, tiny type, overflow clipping, or fixed content heights to fake symmetry.

This is presentation only. Preserve the same server-issued one-time replacement codes, invalidation and audit proofs, `mfa_action=regenerate`, CSRF, fresh-login requirements, current-password check only for Local Database, valid TOTP or unused recovery-code challenge, `Cache-Control: no-store`, authorized factor state, HTMX response, and shared Operational Toast. No backend, schema, provider or security-policy change. Human browser acceptance must still verify the exact candidate and relevant positive/negative state transitions.

## Recovery Security heading and copy alignment — UAT refinement (#3228, 2026-10-26)

Operator accepted the latest enrolled-state recovery mockup with two bounded presentation adjustments to the existing symmetric 7/5 cards: add the single neutral header subtext **“Review safeguards before replacing your recovery codes.”** below the Recovery Security title, matching the Regenerate Recovery Codes heading/hint pattern; and shorten the first of three recovery-flow helpers to **“Verify with a valid code.”**, so it stays on one line at the reviewed desktop density while wrapping naturally on mobile. Preserve same-sized side-by-side action/context cards and the previous inline form/three-step strip. Do not force `whitespace-nowrap`, shrink text below the design standard, or create fake additional password/OTP controls. Existing factor state, authentication, one-time recovery codes and Audit/Toast are unchanged.

## Effective pending MFA state and sensitive history (#5340)

The personal MFA workspace shows Setup Pending only for a committed disabled factor with an unexpired enrollment deadline. Expired or missing deadlines are Setup Expired, with restart guidance; neither is an enabled factor. An enrolled factor stays enrolled even if a stale begin request arrives. Enrollment initiation checks the exact generation and locks the account and factor before testing active state. Account MFA content opts out of HTMX history snapshots; one-time setup and recovery responses retain no-store/no-cache/no-referrer headers, including required-enrollment login responses. These are source controls, not a claim that every browser history or cache behavior has been qualified. Authenticator replacement, cancellation and recent reauthentication remain separate lifecycle work under #5322.

## Personal MFA recent assurance (#5351)

For existing personal setup and recovery rotation, Local Database current-password verification is performed against the locked authoritative account; external-owned identities require a KAORI admission younger than five minutes, not merely Flask-Login freshness. Retain the existing form layout and use concise provider sign-in guidance; do not add a provider password input. The pending setup confirmation retains its originating generation/context and ten-minute expiry. Recent KAORI admission is not verified upstream credential age and must not be advertised as strict primary reauthentication. Strict authenticator replacement remains a separate lifecycle workstream; external replacement is blocked until provider-specific proof is qualified. Actual runtime and visual acceptance remain pending.

## Governed authenticator replacement (#5357)

The enrolled MFA tab retains its accepted recovery action/context cards and adds a native sibling Replace Authenticator section. Local accounts use current password and existing authenticator/recovery proof to start an encrypted five-minute setup; the original authenticator stays active until the new code is confirmed. Use existing Violet controls, guide/status components and one-time QR/manual key presentation. Confirmation returns the replacement recovery codes through the existing one-time response; no seed is projected on normal GET. Cancel only the pending replacement. External accounts receive explanatory unavailable state without provider-password inputs. No active-factor disable, policy override, new navigation or broad layout redesign. Exact-candidate visual and functional acceptance remains pending.

## LDAP governed replacement extension (#5374)

Reuse the existing Replace Authenticator action and setup layout for LDAP accounts with a single eligible configured identity binding. Label the credential field Directory Password, do not render it for Google/GitHub, and do not enable Change Password for LDAP. The strict operation is bounded to explicit LDAP reauthentication through verified TLS and the same stable directory identity; no provider password is stored. Existing active-factor and one-time response protections remain. Unsupported/ambiguous configurations show unavailable guidance. Visual and provider acceptance pending.

## Browser SSO replacement boundary (#5376)

For browser SSO accounts, keep Replace Authenticator visible as unavailable with concise provider assurance and governed recovery guidance. Do not render a provider password or replacement mutation form, offer a misleading account-selection/consent step-up, or imply that a recent KAORI sign-in proves recent upstream credentials. Local and eligible LDAP use the existing replacement workspace. No new tab or global sign-in behavior. Actual rendering/browser acceptance remains pending.


## Personal security posture and four-tab reconciliation (#5323)

The previously accepted four Account tabs are authoritative: Profile & Access, Recent Authentication Activity, Credential Management, and Multi-Factor Authentication. Keep the existing shared query-backed HTMX, no-visible-loading-bar, light/dark, Guide, Hero and table primitives. Profile adds a read-only Personal Security Posture panel paired with Access Posture using shared natural row tracks (#5470) with effective MFA challenge/enrollment policy, idle and absolute session limits and Remember Me eligibility. These are current policy values, not a claim about the current browser's factor verification, live provider status or active devices. Credential ownership remains in the existing identity and credential context. Activity keeps the page-scoped summary/table (default five rows), includes own password-change evidence and labels known personal MFA/lockout outcomes separately from sign-in outcomes; arbitrary metadata and administrative reasons are not rendered. All values remain scoped to the authenticated current account, not request selectors. No global policy controls are exposed in Settings. The source change requires new exact-SHA Visual QA and Human Acceptance; the historical final lock remains the design authority, not proof of acceptance of this candidate.


## 2026-11-29 — Personal MFA state and controls (#5488)
The shared Account Hero has an MFA-specific context using the existing factor state, policy and recovery count only; it makes no current-browser factor assurance claim. Enrollment verification is available only for an owned, unexpired pending setup. Otherwise show explicit next-step guidance, without an actionable confirmation form. MFA actions reuse the canonical action button; zero remaining recovery codes are visibly identified without introducing a configurable threshold. Existing provider-specific assurance, replacement availability, CSRF and one-time secret handling remain unchanged. Exact-candidate state and visual UAT pending.


## 2026-11-29 — Personal authentication evidence classification (#5490)
Keep the current five-event committed preview in this increment. Recognized personal security actions are counted separately from unclassified evidence and from sign-in totals; an error outcome on a recognized security event is Failed, a warning is Review, and success is Success. Preserve exact-user scoping, safe label allowlist, recorded-IP caveat and permission-gated Activity Audit. Filtering and paginated history are a separate implementation increment; no full-history claim or policy change. Runtime evidence pending.


## 2026-11-29 — Local password copy and error association (#5491)
The password form and credential context describe the actual current-password reuse restriction, not a password-history check. Server-rendered field errors use per-field aria-invalid and aria-describedby with alert regions while preserving the existing form, autocomplete and security semantics. Shared reveal/confirmation interaction remains a separate qualification increment; no client-side policy authority. Exact-candidate UAT pending.


## 2026-11-29 — Personal identity and session posture (#5492)
Identity and provider linkage anchor the read-only Profile before access/policy posture. Contextual links lead only to existing MFA/Activity tabs. Current Session projects the request-admitted server deadlines and issued timestamp for the exact authenticated account and generation; missing or mismatched evidence displays Unavailable. Inactivity display is capped by absolute expiry. No polling, session refresh, new storage, active-device inventory or upstream factor assurance. Last Verified Sign-In remains historical evidence. Exact-candidate runtime UAT pending.


## 2026-11-29 — Personal history continuation (#5490)
Supersedes the latest-five-only preview: Recorded Status and Time Range filters apply server-side to the existing exact-user evidence query. Shared registry pagination, default five rows, bounded to 1,000 newest matching records with visible cap disclosure. Summary/Hero count only the displayed page after filtering. Preserve the four tabs, stable descending timestamp/ID order, safe evidence labels, generic failure descriptions and RBAC-gated global audit. Normal GET fallback and Account HTMX replace/push URL; no raw metadata search or new storage. Exact-candidate query, isolation and browser qualification pending.


## 2026-11-29 — Shared credential interaction continuation (#5491)
Supersedes the deferred reveal/confirmation interaction: use the same shared password visibility primitive and delegated controller for Login and the three Local Database Account fields. Independent masked defaults, accessible Show/Hide names, advisory live confirmation feedback, existing server error references and no HTMX history caching of the local password form. Preserve natural 7/5 panel geometry and external provider guidance without password inputs. No client-side acceptance authority or credential persistence. Exact-candidate qualification pending.


### Personal history filter interaction refinement (#5490)
Reuse Activity Audit select-change HTMX and General Compatibility native GET/noscript fallback. Both filters travel together, page resets to one, the existing Account workspace (including Hero and summary) refreshes with push-url and shared indicator. Hide Apply Filters during normal JavaScript-enabled use; expose Reset only for nondefault filters. History header shows matching records (including the cap marker); pagination footer owns page size. Existing evidence query, cap, permissions and pagination are unchanged. Exact-candidate browser acceptance pending.


### Canonical Personal Event History table adoption (#5490)
Supersedes the bespoke history header/filter/reset/footer and fixed five-row presentation. Use separate shared table block/header/icon/title/result count, shared title cells and semantic labels, shared registry filter form, conditional Clear Filters, shared empty state and canonical Showing range / Rows / Previous / numeric / Next footer. Standard Rows 5/10/25/50, default 5, allowlisted through the existing pagination window; preserve filters and Rows across navigation, reset page one on filter or Rows change, and preserve Rows on Clear Filters. Native GET/noscript filter and opt-in Rows submit fallback; see the later #5490 header refinement for the registry-only loading exception. Hero and summary reflect the actual displayed page. Exact-user scope, safe evidence semantics, stable ordering and 1,000-record cap unchanged. Exact-candidate executable and visual acceptance pending.


### Operator UAT refinement — Personal Event History header (#5490)
Supersedes #2225 only for the canonical Personal Event History registry: its filter, Rows, Clear Filters and pagination requests use `components/loading_bar.html` below the title/action row, matching Activity Register. Keep the accessible nonvisual Account tab/mutation indicator and the General/other Account no-visible-bar boundary. Clear Filters uses the standard header action group and appears only for active filters. Remove the redundant Authentication Evidence footer; retain recorded-IP/proxy and secret-exclusion guidance in the existing title Guide. Pagination remains the final normal table row; cap disclosure remains conditional. No data, retention, classification or access policy change. Runtime acceptance pending.


### General Compatibility Registry refinement (#5521)
Retain the accepted Registry + Detail composition, fixed five-product and five-qualification windows, native GET/noscript fallback and stable search controls. Use the shared pagination kernel and filter/navigation styles. Conditional canonical Clear Filters appears in the Integration list header so it refreshes with the results partial without replacing the focused search input. Clear replaces the full General workspace to reset controls. All registry interactions use the stable General workspace latest-request-wins synchronization selector; no visible General loading bar. Qualification, provider readiness, and system.view authority remain unchanged. Exact-candidate browser acceptance pending.
