# Infrastructure Automation → Kubernetes Lifecycle Workspace (v1)

Authority: #556 → #4796; Ansible registration #4834, read-only host evidence #4799, Kubespray preflight/Plan #4800, existing cluster binding #4845 and dedicated UI issue #5157. Infrastructure Automation is a capability under the **existing Operations Center navigation**, not an Ansible/Kubespray top-level menu. The first profile is Kubernetes Lifecycle using Kubespray; other profile adapters can use the same operational control plane when independently admitted.

## Separation of responsibilities

| Surface | Authority |
| --- | --- |
| Integrations → Orchestration → Configuration Automation → Ansible | Canonical `IntegrationInstance`, Git source, profile, connection/source validation, EE reference and four-tab Manage Connection |
| Operations Center → Infrastructure Automation | Permission-scoped, committed-state-only operational **projection** over the selected Ansible connection and future profiles; never provider mutation |
| Jobs & Executions | Canonical `JobExecution` status, queue, committed run evidence, retries and audit |
| Kubernetes Operations / Inventory | Existing `Cluster` and `NodeInventory` from independent Kubernetes API readback |
| `IntegrationBinding` | Exact connection-to-cluster association; not an execution permission |
| Infrastructure Automation host asset/inventory intent (#5155) | Pre-provision Linux host identity, SSH address/port, approved credential ref and immutable snapshot; *not* `NodeInventory` |

The workspace is registered as a nested `platform_operations.infrastructure_automation.index` GET at `/platform-operations/infrastructure-automation/` using the existing Operations Center navigation catalog, breadcrumb, Violet shared Hero/table/Guide/Registry/HTMX components, and `integrations.manage` admission. Ordinary GET reads only bounded canonical PostgreSQL state; there are **no** SSH/Ansible/Git/Kubernetes requests or infrastructure mutation buttons. `jobs.view` and `inventory.view` independently gate Jobs and cluster-binding projections; source connections are visible only with `integrations.manage`.

## Operator workflow

1. Configure the immutable Ansible/Kubespray Git source and its policy under **Integrations → Ansible → Choose → Add Connection → Manage Connection**.
2. Open **Operations Center → Infrastructure Automation** (or follow the connection detail action). The default five-row connection registry searches by canonical name, supports HTMX with full GET fallback, and shows committed source readiness without implying Run authority.
3. Review the existing 8/2 gate preflight, immutable review-only Plan currentness and optional canonical JobExecution history. A source-only or stale/unready connection remains **Blocked**.
4. Review committed Kubernetes associations only when permitted. A binding never manufactures Cluster or NodeInventory, and a committed cluster/node count is not proof of Ansible readiness or verified post-provision success.
5. Once independently approved future issues implement host registry (#5155), remote preflight and worker (#4799/#5066), and non-prod provision/verify (#4801), reuse this workspace; no alternate runner/job/inventory database.

## Compatibility and execution caveats

The 2026 five-year policy #473 governs **API visibility**, not all Kubespray operations. The separate exact-source operation qualification under #5156 must be adopted and UAT-tested before privileged Run controls are designed. Provision/Scale/Upgrade/Node Maintenance/Recovery remain blocked until source/EE/credential/SSH-host-key admission, immutable inventory, maker/checker, maintenance window, target lock, and independent Kubernetes API verification have succeeded. Neither a green source check nor a current review Plan authorizes mutation.

## QA

Use canonical Ruff, Ruff Format, djLint, Pyright, pytest, `verify_ui_reuse` and `verify_ui_style`, CI Developer Check and five Full Admission lanes on the exact issue head. On hosted staging, inspect light/dark and mobile/desktop, keyboard Guide, empty/query pagination/HTMX fallback, wrong identity/permission, stale preflight and Plan, and Jobs/inventory RBAC. Human Visual UAT and real non-production provider verification are separate from CI.

## Hosts & Inventories presentation

The selected connection uses the shared operational section shell and retains Change Connection / Manage Connection. On the inventory tab it owns an all-member scoped posture grid (registered hosts, intended control-plane and worker counts, committed review-gate coverage) and the next operational action. Role totals come from the qualified projection before pagination, not the visible page. Blocked and restricted scopes suppress those counts rather than report zero. The Host Registry uses the canonical inventory block header, title Guide and single Register Host & Role action in the same header position for permitted states. The full-width registry retains canonical columns, shared empty table state, server-backed search, Clear Filters and five-row pagination even when no hosts are registered. Search is applied only after all-member qualification and never changes role totals or inventory fingerprint. Registration preparation belongs in the Guide. The committed provider KV v2 receipt and Kubernetes associations share an Inventory Evidence section. Host enrollment remains registration intent only (#5168); credential trust, preflight and execution are separate gates.

Use shared section introductions above Hosts & Inventories and Inventory Evidence. Display the committed source-check status beside the selected connection name, and align provider-receipt and cluster-association empty evidence typography. The registration action follows the secondary connection-registry action pattern; registration route and permission are unchanged.

The Host Registry uses three peer canonical filter fields (Role, SSH Port, Search Host) with responsive wrapping. Role and default/custom SSH port filters compose with search after all-member qualification; filters persist through page/Rows requests and Clear Filters resets only host filters to page one. The shared Clear Filters action leads the right-aligned table header action group per TABLE_AND_LABEL.md. Registered lifecycle is the only admitted host identity state in this projection; no misleading lifecycle/readiness filter is introduced.

Host registration uses the shared Form + Right Context layout (8/12 + 4/12 on desktop, form-first stacked on narrow screens), canonical Hero, form fields, action bar, contextual guidance and native submit feedback. The selected connection and canonical environment label remain visible above the fields. Cancel and successful registration return to the selected connection's inventory; validation failures preserve submitted values and expose field errors. The registration form contains identity and role only, with no SSH test, credential input or execution authority. The existing #5168 registration, scope, duplicate checks, persistence and activity feedback remain authoritative.

The registration form follows the Ansible Add Kubernetes Lifecycle Connection reference composition: shared Hero metadata and registration posture with Back to Inventory; one section-shell with icon-led subsection headers and title-adjacent subsection Guides; embedded Form Action Bar; ordered Info Flow and Related Page Card to the selected Ansible connection. The Hero reports draft registration intent and separate SSH trust admission, not a validated or executable host. Registration remains in the Infrastructure Automation navigation context.

Successful host registration, update and retirement use one canonical operational activity event after the inventory commit, with queued redirect feedback and persistent Notification Deck visibility. Stable `automation_host_*` keys are classified as Platform Operations for new events; Activity Audit identifies the Linux Host and Infrastructure Automation source. The event includes the committed host ID/name, connection ID/name, environment, provider and role, without endpoint credentials or SSH trust claims. Historical category snapshots are not rewritten. The shared notification persistence retry and honest audit-confirmation behavior remain authoritative; no background JobExecution is created for synchronous inventory registration.

Host Registry presents committed identity, intended role, and private management endpoint using shared table identity, metadata and action patterns. Add and Edit share one Form + Right Context template. Retirement is a separate native destructive confirmation dialog with exact committed name, independent CSRF and expected revision; it disables inventory membership, not the remote machine. Successful mutations and scoped service rejections/failures retain durable operational activity; invalid form submissions use canonical transient feedback and never claim a committed change. Retirement rejection returns to the scoped inventory for fresh review. Existing scope, reservation, revision, exclusive ownership, SSH trust and execution guards remain authoritative.

Host Configuration uses subsection Guides for Host Identity and Access & Inventory Role; redundant static field help is omitted, while field errors and their accessible references remain. Retirement is initiated from each qualified Host Registry row next to Edit, using the committed row revision, a unique native dialog, CSRF and typed confirmation. Edit contains only the update form. The inventory correlation fingerprint belongs to Inventory Evidence, not the table filter/row surface; it is not a provider receipt or execution admission.

Add/Edit use the same shared Info Flow card header geometry for aligned primary and context headers. Registration scope and Plan-currentness limitations use compact semantic callouts, not loose footer text. Host retirement keeps the native dialog controller and POST validation, with shared evidence grid, a semantic impact callout, and an explicit typed-name confirmation section. No global destructive controller changes are needed.

Compact Host Add/Edit uses the shared balanced Form + Right Context geometry for aligned outer edges at desktop, with intrinsic context cards and default layout on validation or operation errors. The retirement impact callout uses a concise sentence; retirement remains inventory-only, audit history is preserved, the remote host is unchanged, and previous Plans require re-review after the fingerprint changes.

## Readiness & Plan presentation

The Plans tab reuses the selected-connection header, resource posture grid and next operational action band from Hosts & Inventories. The posture separates technical review count, execution governance count, Plan currentness and execution admission. Readiness Gates use the canonical table header, Guide, identity cell and status presentation. All gates are shown together without search or pagination because the bounded eight-plus-two checklist must remain visible; their ordering and reason are canonical. Source revision, Plan description and permission-scoped remote preflight receipt belong to Readiness Evidence, not nested summary tiles. No new mutation or trust authority is introduced. Scoped tabs preserve the explicit connection ID; Overview and Profiles remain estate-level. The current Change Connection registry navigation remains unchanged pending a separately reviewed same-tab scope switching design.
