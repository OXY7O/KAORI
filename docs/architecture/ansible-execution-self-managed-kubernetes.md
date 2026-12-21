# Ansible execution and self-managed Kubernetes lifecycle — design contract

> **Scope:** design/decision contract for #4796, building on approved Infrastructure Automation foundation #556 and proposed hybrid execution-boundary context #1907.  
> **Stage (2026-12-21 WIB):** agreed execution, repository, worker-bundle, lifecycle and operator-journey direction. This is a design record, not a runtime receipt or approval of all proposed profiles. An initial disposable 1+2 pilot is still the acceptance gate in #5172; no completed Apply, independent API verification or canonical registration is asserted here.  
> **Admission:** Dev Container pre-admission / Human UAT review; official admission **HOLD**.

## 1. Authority and ownership

Use the existing KAORI Integration Kernel, canonical JobExecution, Activity Audit, scoped RBAC, and Kubernetes managed asset/integration ownership. This contract extends — and must not silently widen — #556's initial existing-Linux-host MVP, which explicitly excluded Kubernetes automation and VM provisioning.

**Ansible executes; KAORI orchestrates; Git defines; Evidence proves.**

| Responsibility | Authority |
|---|---|
| Cluster topology intent, risk/approval/maintenance policy, immutable run provenance, normalized execution/audit evidence | KAORI |
| Playbooks, roles, collections, Ansible facts, execution semantics, error/events, check/diff | Ansible and selected upstream automation |
| Self-managed Kubernetes bootstrap and supported in-place lifecycle implementation | A separately qualified, revision-pinned Kubespray adapter; cluster operator retains ownership |
| Kubernetes node/workload/etcd health, Kubernetes version, and authoritative postconditions | Kubernetes API and cluster-native mechanisms |
| Linux host allocation/creation, power and underlying compute lifecycle | External virtualization/compute provider, **outside first pilot** |
| Managed Kubernetes control-plane provisioning and upgrades | Its own cloud/provider lifecycle API and a separate future KAORI adapter |
| SSH, become and other secrets | Approved secret authority and short-lived worker reference; never Git inventory, KAORI ordinary persisted state, event logs or output |

The canonical Integration hierarchy is capability first, provider second, instance third. The canonical Ansible connection is **Integrations → Orchestration → Configuration Automation → Ansible** (provider, followed by its connection/instance). Provisioning and infrastructure lifecycle actions belong to **Operations Center → Infrastructure Automation**; routine Kubernetes-native observation and operations remain in their existing Kubernetes domain. See the scoped workspace and provider contracts below. The existing `Cluster` managed asset and `KubernetesConnection` (kubeconfig/API/TLS) keep their established ownership.

## 2. Initial supported target

- **In scope:** existing, approved Linux VMs or bare-metal machines reachable over an authorized SSH boundary; fresh non-production self-managed Kubernetes cluster; explicit per-cluster binding and verified post-install adoption into existing Kubernetes Integration.
- **Initial pilot:** one control-plane machine and two worker machines, strictly non-HA and disposable/non-production, for validating create → independently verify → register first (#4801/#5172); controlled worker OS patch → reverify is the separately owned follow-up (#4802).
- **Not in scope:** creating VMs; Kubernetes managed services (EKS, AKS, GKE, OKE); generic kubeadm/CA certificate renewal; production unattended patch/upgrade; arbitrary Ansible console; playbook authoring UI; provider token/root-secret storage. See #4445 for currently approved monitor-only Internal Certificates.
- **Next separately approved scopes:** HA/control-plane maintenance, supported Kubernetes version upgrades, CNI/CSI and other add-on upgrades, node join/remove/replace, drift/compliance, recovery, managed-provider lifecycle adapters.

Do not equate OS security patching, kubelet/Kubernetes version upgrade and CNI/CSI upgrade: each must have independent preflight, execution, compatibility and verification contracts.

## 3. Execution topology

```text
KAORI Flask / HTMX (request + authorization)
        |
PostgreSQL: Plan / Approval / JobExecution / committed evidence
        |
Existing Redis/Celery infrastructure
        |
Dedicated, queue-isolated Automation Worker (not Flask process)
        |
ansible-runner (Python interface and event/artifact handling)
        |
Pinned and isolated Ansible Execution Environment
        |
Immutable selected Git revision and scoped execution inventory
        |
Approved SSH + become network boundary
        |
Existing Linux hosts → self-managed Kubernetes
        |
Independent native API/provider read-back → committed verification / Activity Audit
```

`ansible-runner` is a library/CLI; it is **not itself a VM or scheduling service**. **Accepted long-term default:** dedicated logical KAORI Celery automation worker/container with a separate queue and controlled pinned execution environment. **Maintainer clarification (2026-12-18):** include this dedicated `automation-worker` service in the same KAORI deployment bundle and lifecycle as its other workers, with its own `automation` queue. The initial lab's three VM hosts are infrastructure targets, not three automation workers. Keep ordinary workers away from the privileged queue and preserve separate pinned execution-environment/image, dependency, credential, and resource isolation. The dedicated worker is a service/container, not an obligatory separate VM, bundle, Ansible server, or second scheduler. A separate host placement is optional only when an explicitly qualified isolation/network requirement calls for it. This decision changes desired deployment packaging, not the current admission/runtime flags; older opt-in worker docs are historical implementation boundaries until the bundle change is implemented and qualified.

Use existing canonical queue/worker registration, retry/lease, JobExecution and audit contracts; **do not create a second scheduler, generic shell endpoint, private job-state model or synchronous web-request mutation**. Queue `automation` is the existing dedicated route; actual resource limits, concurrency, service wiring, image qualification, runtime security and allowlisted operation registration must be verified in the owning worker implementation issue. Worker presence/health alone cannot confer execution authority. Conversely, a denial caused by missing or mismatched service wiring is a concrete product/configuration defect to resolve against the canonical contract, not a reason to introduce another worker bundle or loop through the same failed check. Preserve independent trust/approval; give actionable first unmet prerequisites and support re-evaluation after correction, not blanket bypass.

Runner process exit code and native Ansible `successful` are **execution outcomes**, not proof that the cluster/worker is safe or healthy. Persist an independent postcondition verdict from actual authorized provider read-back. Unknown/partial failure must stay Unknown/Failed pending recovery, never be represented as successful by optimistic UI.

## 4. Automation repository authority

**Accepted operator decision (2026-11-15):** `OXY7O/kaori-operations` is the dedicated Git authority for operational automation source; the repository exists. Its current visibility is **public**, so real infrastructure inventory, secrets, credentials, kubeconfig, private topology or sensitive internal procedures must not be committed. The initial read-only source and tests are tracked by `OXY7O/kaori-operations#1` / Draft PR #2. This decision is not authorization to create a production cluster.

```text
kaori-operations/
  ansible/
    playbooks/
    roles/
    collections/
    inventory/examples/         # schema/sample only — NO private hosts or secrets
  kubernetes/self-managed/
    kubespray/                   # pinned upstream source reference/compatibility metadata
    provisioning/
    maintenance/
    verification/
  execution-environments/       # reproducible build definitions and digests
  runbooks/
  tests/
  docs/
```

**Inclusion rule:** operational automation *source* and testable operational runbooks across approved domains. **Exclusion rule:** KAORI application/model/routes/UI, real inventories and credentials, mutable runtime artifacts/logs, binary EE images, arbitrary personal scripts, full vendor-source fork, and live infrastructure state.

Pin and record repository identity, commit SHA, upstream Kubespray release/commit, Ansible/collection versions, execution-environment image digest, target host inventory snapshot/identity, approved profile, requester/approver, Plan/preflight signature, execution event digest, verification timestamp and authority. **Never execute a mutable branch tip without resolving and freezing a commit.**

## 5. Governed operation sequence

```text
Observe committed target state
→ qualify source, scope and privileged actor
→ resolve exact Git + EE identity
→ Plan & impact/preflight (check/diff only where supported)
→ review + maker/checker approval + maintenance window
→ refresh target state and reject stale/changed target/preflight
→ resource-scoped execution lock + canonical JobExecution
→ Ansible operation in isolated worker
→ trusted Kubernetes API / host read-back
→ commit verified result + audit + fresh inventory observation
→ release lock or record explicit intervention/recovery
```

For provisioning, validate OS/support matrix, clock sync, DNS/reachability, privileged SSH host-key trust, swap/firewall requirements by approved upstream version, network CIDR overlap, control-plane endpoint, VM resources and candidate CNI/CRI. Check mode may be partial: do not claim complete dry-run support when upstream modules do not support it.

For worker OS patching, verify spare scheduling capacity and PodDisruptionBudgets before cordon/drain, then run scoped package operations, reboot only when required, verify node Ready, network/storage/workload readiness and uncordon. Failed drain/patch/reboot keeps the node in a safe explicit state; automatic uncordon must not hide unknown health.

For future cluster upgrades, validate supported minor-version path, etcd backup/recovery, control-plane quorum, add-on/CRI/kubelet compatibility, per-node ordering, disruption budget and user-approved stop conditions. **Do not promise generic in-place version downgrade as rollback.**

## 6. Lifecycle design — Day 0, Day 1, Day 2 and continuous operations

### 6.1 Day 0 — profile, source, existing hosts and readiness

- Use one canonical Kubernetes Lifecycle automation profile (Kubespray) with reviewed, source-qualified compatibility. Register the Ansible connection via Choose Automation Profile → Validate Source → Save Connection. Source registration, connectivity/facts, and runtime eligibility are separate; no implicit execution permission.
- Reuse `AutomationHostAsset` / `AutomationInventoryAssignment` for existing Linux host enrollment, intended role and environment; bind scoped secret references and independently verify SSH host keys. Live inventory, tokens, private topology and kubeconfig are never published in Git.
- Keep **Cluster Profile** (versioned desired intent) distinct from **Inventory** (exact host membership and roles) and **Plan** (immutable operation, currentness, approval/window). A profile comprises topology, endpoint, etcd, Kubernetes/source compatibility, OS, CRI, CNI, DNS/CIDR, Service LoadBalancer, application routing, storage and selected add-ons. Do not invent native Kubespray variables; map only from the approved pinned source.
- Read-only worker facts feed the eight technical preflight gates: immutable Git source, self-managed target scope, source/EE, host/privilege, OS/capacity, CIDR/network, DNS/clock, topology/CRI/CNI. Two independent execution-governance gates cover worker/inventory and Plan/approval/window. 8/8 technical gates means Ready for Review, not permission to Apply. Both independent execution-governance gates and fresh authorization remain necessary. Exact current source, inventory, host identity, credential generation, provider facts and Plan fingerprint must remain in scope.

#### Topology and networking direction (2026-11-30)

The maintainer accepted a reusable HA/LB topology direction for later qualification; only the non-HA pilot is currently in scope. These are example presets, not capacity limits or admitted combinations:

| Profile | Example topology | API endpoint direction |
| --- | --- | --- |
| Development | 1 control plane + 2 workers | Direct / non-HA |
| HA Compact | 3 control planes with colocated etcd + 2 workers | kube-vip candidate |
| HA Standard | 3 control planes with colocated etcd + 3 workers + 2 LB hosts | HAProxy/Keepalived candidate |
| HA Enterprise | 3 control planes + 3 dedicated etcd + 3 workers | Existing redundant external LB |

Qualify etcd quorum, failure domains, DNS/VIP, listener/backend routing, TLS SAN and address reservations plus controlled API/LB/etcd failover. A separate approved source role/Plan owns an Ansible-managed LB; an existing external LB remains externally authoritative.

Keep API endpoint HA, CNI/service datapath, Service LoadBalancer (L4 IPAM/advertisement) and application gateway (L7) independent. **Evaluation candidates, not selected as mandatory defaults:** Cilium/eBPF with qualified kube-proxy mode, LB IPAM and L2 or BGP, Gateway API with Cilium/Envoy or other qualified implementations, optional Hubble. Retain qualified Calico/MetalLB alternatives. Prevent duplicate address allocation and competing controllers, and qualify actual kernel, OS, source, EE, CNI/CRI, MTU, CIDR, DNS, routes, CRD/controller and API compatibility. Gateway API-first is a proposed greenfield direction; existing Ingress is not silently removed/migrated. Admission of each profile depends on #5156 and dedicated non-production UAT.

#### Trust & Issuer Setup — one-time environment bootstrap, then governed UI requests

Maintainer clarification, 2026-12-18: the X300 disposable lab uses an independent Ed25519 deployment signer generated outside the KAORI repository, Dev Container and OpenBao. Its private key remains with that external custody boundary. Only the public trust anchor is installed in the lab authority volume. Production must establish its own independently owned signer and trust anchor; do not reuse lab keys, private paths, endpoints or receipts. This is a design record, not proof that all required runtime receipts or the UI workflow are qualified.

The two key pairs have different jobs. Never let the provider being verified establish its own trust root.

| Key / authority | Private key and owner | Public verification data | What it proves |
| --- | --- | --- | --- |
| Deployment signer (Ed25519) | Separate authorized deployment/recovery signing system; outside KAORI and the provider being assessed | `root.pub` in KAORI's deployment-owned, read-only authority mount; consumed by the application and dedicated worker as applicable | Authenticity of the independent deployment and challenge-custody receipts for the exact OpenBao deployment and issuer identity |
| OpenBao credential issuer (Ed25519 Transit) | Non-exportable native key in the qualified OpenBao Transit engine, under separately scoped native policy | Transit key name/version and native public-key digest read and pinned through the existing issuer contract; no manual copy to KV | Possession of the enrolled issuer key and authenticity of qualified typed credential-version statements; does not itself authorize access or execution |

The canonical #5245 / #5204 contract uses the deployment-owned, root-controlled read-only directory `/run/kaori/issuer-authority`, not an OpenBao KV upload or an application-writable directory. Its separately pinned `root.pub` uses raw lowercase hex. Independent signed JSON receipts use exact `payload` and `signature` fields: `deployment-<deployment_ref>.json` for the qualified deployment and `custody-<challenge_sha256>.json` for the specific enrollment challenge. Receipts bind provider/deployment identity, instance/namespace/mount, Transit version and key digest, distinct owner/checker and validity; they are not secrets and must still be protected against unauthorized substitution, rollback and replay. No private signing key is mounted into KAORI or the worker. The provider-native versioned Transit signature is a separate proof from the external deployment/custody signature. A valid signature is not by itself an approved issuer, SSH grant or permission to Apply.

**Stage A — Environment bootstrap (one time per environment; requalify on rotation or material change).**

1. An authorized deployment owner creates/holds the external signer in the independent signing system and establishes its public trust anchor in the deployment-owned read-only volume. Confirm the application and automation worker use the same admitted anchor and evidence for the appropriate environment. Do not generate or export a production private key from the KAORI UI, application or worker.
2. The authorized provider owner prepares the separate non-exportable Ed25519 issuer key in OpenBao Transit under the approved policy. KAORI reads native cluster identity, the exact Transit key/version and public-key digest through its qualified provider boundary.
3. The external authority signs and publishes the exact deployment evidence in the trusted directory. KAORI verifies it with `root.pub` and cross-checks independently observed native OpenBao identity and key metadata. Installing a public key alone, or green OpenBao health, is not sufficient readiness. No JSON is stored in OpenBao to establish this external authority.

**Stage B — Normal issuer request / approval UX (target design; implementation and Human UAT tracked by #5245).**

```text
Operator: Setup Issuer → Request
        ↓
KAORI: current deployment evidence + exact scope → pending request/challenge
        ↓
Super Admin: notification + Inbox → review request and Verify / Approve
        ↓
Qualified independent custody receipt and native Transit possession signature
        ↓
KAORI: verify exact evidence, role/scope, expiry, challenge and signer/version
        ↓
Commit active issuer revision + audit → notify requester / update Inbox
        ↓
Setup Issuer modal: Verified (only after committed successful verification)
```

- The setup requester uses the existing provider modal. The request is bound to the current provider/deployment, issuer key version, exact scope and authenticated requester; it is not a download-and-upload exercise. Notify the independent checker and persist request state in the existing Inbox/notification surfaces. A modal-visible result or shared persistent notification must remain visible when a toast would be obscured; reuse the shared UI patterns.
- The maintainer requires **Super Admin only** for approval in this Kubespray issuer setup flow (18 Dec). That role is an additional eligibility restriction on the existing explicit approval permission, exact issuer scope, current grants, distinct authenticated maker/checker and verified independent custody, not an implicit super-admin bypass. Reconcile this product restriction with the current Access / #5245 contract before enabling the workflow. Non-Super-Admin, the same requester, stale/revoked role/grant, wrong scope, expired challenge or unavailable evidence must fail closed server-side; hiding an action is insufficient.
- The checker reviews the canonical request in the UI; they do not generate either key pair on every Request, upload JSON to OpenBao KV or copy private keys. The external signer must publish independently qualified current challenge-custody evidence and the native Transit key must produce its version-bound possession signature through an admitted signing/authorization mechanism. The UI may present request and verification status, but must not pretend to sign on behalf of independent authority or move its private key into KAORI. **UI-only routine approval is the desired operator experience; the current architecture still requires these external proofs.** The approved publication/signing mechanism must be available and independently verified before the manual external handoff can be removed. If not available, the actual state is Blocked with an actionable missing-evidence reason, not Verified. Do not claim an automated signer integration already exists.
- Separate long-lived environment key custody from short-lived proof and request lifecycles. The existing contract limits deployment/custody receipts to 24 hours, custody no longer than the challenge/deployment receipt, and the single-use enrollment challenge to a maximum of 10 minutes. These are current design limits, not a claim of the complete UI request TTL. Request expiry, Inbox/modal status propagation, role changes, revalidation, rejection/revocation and no replay must be tested end-to-end using the canonical service; any distinct request TTL must be settled in its owning contract. Reissue a fresh challenge after expiry; never reset/reuse an old challenge or silently fall back to an older active revision.
- On successful verification, commit the active issuer revision, consumed challenge and mandatory Activity Audit atomically. Notify both roles through existing lifecycle/status surfaces; the requester sees Verified only after committed read-back. If any check fails, show the truthful pending, expired, rejected or blocked state and preserve recovery ownership. No secret or raw signature should be placed in Inbox, logs, Git, Celery args or JobExecution evidence.

**Stage C — What this unlocks for Kubespray.**

A verified issuer is only the prerequisite for qualifying exact typed SSH credential versions and scoped credential-use grants. It does not authorize host access by itself. Independently bind the grant to the inventory member, host and SSH host key, exact source/operation, credential/version, worker identity and expiry; qualify the worker and read-only host facts. Then evaluate the separate 8+2 readiness gates, immutable Plan and authorized bounded Apply. Never combine issuer setup approval with runtime activation, Plan approval or infrastructure mutation. #5184 owns typed credential-use scope, #5562 owns admitted runtime transition, #4800 owns Plan and #4801 owns the separately authorized provisioning Run. Full pilot acceptance remains #5172.

### 6.2 Day 1 — provisioning, verification and adoption

```text
Registered source + hosts + independent SSH trust
→ Worker facts / 8 + 2 gates
→ Immutable current Plan / maker-checker / window / target lock
→ Canonical JobExecution / dedicated automation-worker
→ Pinned Ansible Runner + allowlisted Kubespray operation
→ Independent Kubernetes API / node and core health read-back
→ Atomic canonical Cluster / KubernetesConnection / IntegrationBinding
→ Run evidence / audit / daily operations
```

- For a new cluster on existing authorized hosts, execute only the approved provisioning profile against the exact locked targets. A fresh Apply is not the route to adopt an existing cluster.
- For an already-running self-managed cluster (a later separately qualified adoption/maintenance route), the existing Kubernetes connection/asset and read-only inventory association are the canonical starting point. Establish independent Kubernetes API identity, exact host-to-node/inventory correlation, admitted source/profile compatibility, trust and separate operation authorization before enabling maintenance. Binding/read-only import alone is not retroactive evidence that Kubespray created or manages it. Provider-managed clusters stay provider-authoritative; no Kubespray Apply as an adoption shortcut.
- Worker eligibility, durable one-Run claim, bounded watchdog, privately staged Runner files, exact inventory and recap qualification belong to the existing #4801 implementation. Temporary secrets/keys stay ephemeral and scoped; never publish them in evidence or job payload. Fail closed on mismatch/drift, untrusted host, expired grant, duplicate claim, missing worker, unsupported topology, failed readiness or conflicting activity.
- Pre-registration verification must obtain independent API/TLS/identity authority (not Runner-supplied admin credentials or self-attested success), then check actual cluster identity, expected nodes Ready, control-plane/etcd and core system/DNS/network health. Reuse the canonical asset/binding transaction and committed evidence; ensure no temporary active asset, duplicate registration or partial success. See the #4801/#5172 pre-registration trust design.
- The first real pilot is exactly one control plane and two workers. Source sync, image-build smoke, worker up, localhost checks, fixture/CI tests and a successful Runner recap do not prove that pilot passed.

### 6.3 Day 2 — governed maintenance

For every action, qualify the selected cluster and exact node(s), current observed state, source/EE/credential authority, compatibility, workload impact, backups/recoverability, independent approval, maintenance window, exclusive scope and current Plan. Use separate operation profiles, not a generic Apply or shell UI.

| Operation | Owning issue | Expected sequence / safety boundary |
| --- | --- | --- |
| Worker OS patch | #4802 | Check PDB/capacity/DaemonSet and workload/local-data impact → cordon/drain respecting eviction and bounded timeout → patch → reboot only if required → verify node, workload, network and storage → uncordon only if safe and previously schedulable. No PDB bypass, no automatic uncordon on unknown health. |
| Join / scale-out / scale-in | #4895 | Verify exact membership, roles and capacity; qualified native Kubespray join/remove; drain worker before removal; verify expected nodes, quorum, membership and workload readiness. Ambiguous/orphaned node requires reconciliation, not auto-delete. Control-plane/etcd membership changes are distinct qualified operations. |
| Kubernetes / component upgrade | #4896 | Verify supported version path and component/OS/CRI/CNI/CSI compatibility, deprecated APIs/webhooks/CRDs, backup and quorum; controlled ordered rollout and independent read-back per phase. No unsupported version skipping, blind downgrade, or simultaneous writers for add-ons. |
| Backup / restore / recovery | #4897 | Independently verify protected backup reference, identity, checksum/revision, encryption, offsite/retention, RPO/RTO and recovery owner; restore only through a separate approved Plan/window and isolated drill. Etcd snapshot is not workload/PV/application backup. No automatic retry or restore on unknown Run. |

Retain original schedulability state, stop on unexpected effects, and preserve canonical JobExecution, sanitized evidence, affected scope and recovery owner. Do not release exclusive scope as verified success if recovery/verification is unresolved.

### 6.4 Daily operations and assurance

- Once independently registered, the same canonical Cluster, NodeInventory and IntegrationBinding feed Kubernetes Operations / Inventory and existing monitoring, security and intelligence views. Normal UI reads committed evidence; source freshness and Unknown/Blocked are explicit.
- Observe node/cluster/component health, version/compatibility, capacity and workloads; review drift/compliance, patch availability, backup health and maintenance readiness. Schedule supported read-only observations through the existing scheduler. Any remediation or supported scheduled mutation requires the same approved Plan/Run boundary; no automatic privileged action merely because a finding exists.
- Correlate Kubernetes PDB/replicas/placement, Prometheus/Alertmanager health, Git revision, registry artifact risk, credential trust and available network evidence through existing domains. Surface explainable blockers, affected services, evidence freshness and recovery ownership. KAORI approval and native Kubernetes admission are separate.
- Security baseline candidates: native PSA/PSS/CEL admission and qualified Kyverno; NetworkPolicy enforcement by qualified CNI, optional Cilium/Hubble; staged audit/warn/enforce, scoped expiring exceptions, DNS/API/workload allow rules and connectivity checks before default-deny. Provider-native report/enforcement is authoritative; no second policy engine or universal enforcement inferred from object existence. See #720/#716/#721 (candidate refinements, not mandatory provider selections).
- GitOps coexistence direction: intended Argo CD candidate. GitHub Actions owns build/test/scan/sign/publish and reviewed desired-state change; Ansible/Kubespray owns bootstrap/host/cluster foundation; Argo CD owns pull reconciliation of explicitly assigned Kubernetes manifests. Native Kubernetes controllers retain actual state and their owned fields. One desired-state writer per declared resource/field scope. No CI direct deploy to the same GitOps-owned object, implicit add-on adoption or competing Kubespray/GitOps writers. Handoff requires explicit ownership, source-equivalence, compatibility and independent health/rollback verification. Coordinate in-flight sync/maintenance, avoid global disable, and use separate approval for native sync/prune/restore. Argo CD integration and GitOps mutation are later independent workstreams, not pilot requirements.

### 6.5 Operator experience

Use existing navigation (not a new standalone Kubespray top-level domain):

| Surface | Responsibility |
| --- | --- |
| Integrations → Ansible | Configuration; Validation & Capabilities; Runtime & History; Inventory & Lifecycle. Source/runtime trust and committed connection evidence, not a second operations console. |
| Operations Center → Infrastructure Automation | Overview, Profiles, Hosts & Inventories, Plans, Runs & Evidence; explicit connection scope preserved between scoped tabs. Bounded next action, readiness and operation-specific review. |
| Jobs & Executions / Activity Audit | Canonical execution state, operation evidence, audit and recovery. |
| Kubernetes Operations / Inventory | Independently registered canonical cluster/node facts and existing daily operations; no duplicate cluster registry. |

Use the canonical Violet Hero, shared tables/cards/forms, modal/Guide and status components, light/dark, responsive and keyboard accessibility, HTMX with GET fallback, default five-row paging. The maintainer's 2026-12-18 UI review favors compact, aligned summaries and shared capability-style modal/detail disclosures for long content instead of uneven tall cards or flat text-heavy blocks. Keep key operational posture, next action and denial reason visible; put extensive detail/evidence in the relevant shared detail surface rather than inventing a new component. This is design guidance; actual UI acceptance needs browser review. Functional Kubespray E2E has priority over cosmetic iteration.

#### Agreed operator journey — 2026-12-21 WIB

The maintainer agreed the following first-pilot operator experience. It refines the presentation and orchestration order above without changing the canonical authorities, existing security policy, or operation admission rules. This is the target design to reconcile against the existing implementation, not a claim that the target is deployed or accepted in UAT. Reuse the existing workspace navigation and Violet shared components; do not introduce a parallel wizard, executor, provider registry or job ledger.

| Surface | Operator responsibility | System responsibility / boundary |
| --- | --- | --- |
| Platform administration (Day 0, setup/upgrade/rotation/recovery) | Authorized administrator qualifies the inventory scope, publisher, issuer, worker, EE and independent trust/custody, rather than requiring routine operator manual cryptography. | Existing independently controlled signers, provider custody, narrowly scoped identities, verification and read-only trust delivery remain authoritative; unavailable or revoked authority blocks the affected action. #5245, #6460, #6477, #5186, #5690. |
| Ansible integration | Choose Kubernetes Lifecycle profile, validate the approved Git revision and register the connection. | Source validation is not credential/SSH or execution authorization. #4834. |
| Hosts & Inventories | Register/edit/inspect/retire existing hosts, assign topology/roles, select credential and SSH trust references, configure network intent, request inventory review and explicitly publish the approved inventory. | Canonical asset/assignment identities; deterministic immutable snapshot and current receipts, no duplicate NodeInventory or raw secret material. #5155, #5161, #5162, #5168, #5257. |
| Readiness & Plan | Review prerequisites, run the separately authorized read-only preflight, generate immutable Plan and request independent checker approval. | Committed evidence from the owning services; existing eight technical plus two independent governance gates, currentness, expiry, target reservation and window. #4799, #5186, #4800, #5163. |
| Work Inbox | Independently review the exact inventory snapshot and, separately, the exact mutation Plan. | Distinct maker/checker, scoped permission, currentness and atomic audit. Inventory approval is never publication or Apply authorization. |
| Runs & Evidence | Explicit Manual Apply after all required authorization and window checks; monitor the canonical Run and inspect safe evidence. | Dedicated worker executes only the pinned approved operation and reports truthful progress/outcome. Independent verification and canonical registration are automatic only after their owning authority checks pass. #4801, #4845, #1517, #5172. |

**Hosts & Inventories — configuration ownership and publication.** Show one coherent inventory readiness section (not scattered status-only modals) for Review → Publication → Verification. The selected host/assignment owns its credential and SSH trust references, not the Plan. Support individual and bulk credential assignment to explicit selected hosts; each binding must pass the existing scope, permission, lifecycle, eligibility and audit requirements independently. No implicit granting, credential copying/exposure, bulk permission shortcut, or cross-scope assignment. Actual trusted SSH connectivity and privilege evidence belong to the read-only preflight, not registration or linking status.

1. Register and assign existing allowed hosts; configure network intent and preview/check the exact inventory. A checked preview neither publishes nor contacts hosts.
2. Operator requests independent review of the exact snapshot; the authorized independent reviewer uses Work Inbox and the existing review contract. Review approval covers the snapshot only.
3. **Operator-triggered publication:** after a current review and separately qualified publisher, the operator explicitly selects Publish Inventory. The publisher—not the web requester—uses its bounded provider identity to perform immutable approved snapshot publication, exact readback and canonical receipt correlation. Publisher authority is a prerequisite of this step, not a separate operator lifecycle stage. Never fall back to a root/operator token or a self-authorizing web service.
4. Automatically run the native offline Ansible inventory parser against that exact committed provider receipt when the existing job/worker/actor and freshness authorities allow it. If not admissible, show a truthful blocked/pending state and the required action; do not bypass the authorization gate. Parser verification is not SSH, preflight, or Apply.
5. Inventory Ready means current reviewed snapshot, matching committed publication/readback evidence and valid parser verification. An exact still-valid historical receipt may be reused under its owning currentness contract. Do not republish a valid same snapshot merely to turn a status green. If a parser fails, retain the matching receipt and permit only separately eligible parser re-verification. Changed host/role/network/source or binding/authority state and expired evidence invalidate only the affected evidence according to existing owning rules; no automatic overwrite, old approval transfer, or resurrection after newer failed evidence.

Use meaningful semantic status, first blocker, and a single contextual next action. Keep publisher authority, expiry, fingerprint and evidence details inspectable without making them routine manual ceremony. The UI must distinguish linked credential references, independently trusted SSH identity, actual reachability and verified privilege. These status names describe user-facing projections, not new persistence enums or independent authorization grants.

**Readiness & Plan — three sections.**

- Execution Readiness: consume current inventory, credential/access configuration, and worker/EE/operation authority state from the existing services. Report the actual first missing prerequisite; do not duplicate host or credential administration.
- Technical Preflight: explicitly authorized remote read-only worker facts and existing eight technical gates. Keep the two independent governance gates separate; Ready for Review is not permission to mutate.
- Plan & Approval: materialize the existing immutable Plan bound to current source, EE, inventory receipt, host/access references, preflight evidence and expiry. Separate maker/checker approval, valid change window, current evidence, target exclusion/reservation and exact operation authorization. Show Not Generated, Draft/Pending Approval, Approved, Ready for Execution or Consumed and applicable exception outcomes as projections of the existing canonical lifecycle; do not invent new stored states or allow self-approval.

**Runs & Evidence — Manual Apply and recovery.** After approval, the operator explicitly selects Apply during the valid window; do not automatically start on approval or schedule first-pilot mutation. Revalidate all evidence and authority at the execution boundary, then use the canonical JobExecution, dedicated queue, one-use claim and pinned Runner. Show queued, preparing, running, verifying, registering and final outcome from actual evidence; a progress percentage is only displayed if supported by trusted progress data. Successful Runner recap alone is not successful provisioning. Independently verify Kubernetes API/TLS identity, expected Ready nodes and control-plane/etcd/core health, then atomically use the existing canonical Cluster/KubernetesConnection/IntegrationBinding and audit transaction. No duplicate asset or early success.

Failure, partial or unknown mutation must retain truthful Run state, sanitized evidence, scope protection and recovery owner. **No automatic Apply retry, rollback, or infrastructure cleanup.** Preserve required ephemeral credential and Runner workspace cleanup. Manual governed recovery requires independent target-state assessment, failure review, a separately qualified action/Plan, approval, window and readback; unsupported recovery operations remain explicitly blocked under their owning issues (including #4897). Only eligible read-only/non-mutating checks may retry safely under existing bounded policy. Scheduled Apply, node OS patching, scale, upgrade, advanced backup/recovery and compliance are separate follow-ups, not newly admitted pilot capabilities.

**Execution order for the gap assessment.** Compare this agreed operator journey to current repository source, exact PR/tree identity and actual retained Development evidence, then map each gap to the existing bounded owner before implementing. Reconcile existing issues and dependencies; no umbrella implementation branch or duplicate architecture. Use the existing Dev Container, exact-SHA targeted and integrated tests, security negatives, shared Violet visual/keyboard UAT and the real non-production 1+2 pilot under #5172. Do not repeat unchanged passing evidence without a relevant change. Acceptance of this design is not authorization to create signer/grants/receipts, publish inventory, enroll credentials, dispatch remote work, apply to hosts, enable execution, run official admission or promote/release.

## 7. Bounded implementation workstreams

1. **#4799 — IA execution foundation:** register provider/execution instance and Git source; secure credential references; dedicated worker route; read-only connectivity/facts pilot; canonical JobExecution/event redaction and tests. Extend existing Integration Kernel instead of a new provider framework.
2. **#4800 — Self-managed provisioning readiness:** define approved, version-locked Kubespray profile, existing-host inventory adapter, preflight support matrix and verified non-mutation Plan; negative authorization/network/secret tests.
3. **#4801 — Non-production create & verify:** approved provision run, Kubernetes API qualified registration/binding, inventory synchronization, independent cluster health assertions, audit and exact-candidate UAT.
4. **#4802 — Single-worker maintenance:** bounded drain → OS patch → conditional reboot → health check → uncordon with failure-safe controls, PDB and capacity gates.
5. **#4895 — node join/scale-out/scale-in; #4896 — Kubernetes and component upgrades; #4897 — backup, recovery and ambiguous-run reconciliation.** Separate maintenance/use cases, compatibility, negative tests and independent read-back; #5172 owns the integrated real-lab acceptance gate, #5156 operation qualification.
6. **Future lifecycle:** HA qualification, control-plane maintenance, schedules/compliance, GitOps/provider-specific adapters and security baseline under distinct authorities. No expansion of the pilot.

Each workstream needs an issue-first branch, tests mapped to existing Gherkin/pytest where available, a protected isolated real-provider UAT target, and explicit Human Acceptance before any production use. No external mutation may be inferred as authorized from #4796.

## 8. Pilot acceptance and negative evidence

- Register/read-only discover existing hosts with explicit SSH host-key policy; invalid credential, unreachable host, untrusted host key and revoked scope must not cause mutation.
- Freeze a source commit + EE digest and show exactly what target/operation would execute; stale Plan or changed inventory must require renewed preflight/review.
- Reject unauthorized actor, missing approval, conflicting concurrent Run, outdated source and out-of-window maintenance request without side effects.
- Provision one non-production self-managed cluster through the **approved** adapter only after infrastructure mutation authorization; prove Kubernetes API reachability and correct Kubernetes Integration binding, not only runner exit code.
- Patch one non-production worker with safe cordon/drain + PDB handling, package manager execution, conditional reboot and post-change node/workload read-back. Preserve a truthful partial/unknown result if verification fails.
- Track exact Git SHA / worker image digest / candidate environment, sanitized logs/events, real provider read-back, committed evidence, Activity Audit and scenario-to-test mapping.

Architecture assessment alone is not a test PASS. Provisioning acceptance (#4801/#5172) and post-provision maintenance acceptance (#4802/#4895/#4896/#4897) are separate. A successfully registered pilot does not admit later mutation profiles. Official Developer Check, Full Admission, production activation and deployment remain **HOLD** until separately authorized.

## 9. Related authority and status boundaries

- [Foundation #556](https://github.com/OXY7O/KAORI/issues/556), [architecture #4796](https://github.com/OXY7O/KAORI/issues/4796), [integrated acceptance #5172](https://github.com/OXY7O/KAORI/issues/5172), [provisioning #4801](https://github.com/OXY7O/KAORI/issues/4801).
- The dated design decisions (HA and networking, maintenance/security, GitOps) are preserved in #4796 comments of 2026-11-30. Detailed criteria live in the individual child issues.
- Related architecture source on the review workbench: `infrastructure-automation-lifecycle-workspace-v1.md`, `ansible-kubespray-preflight-plan-v1.md`, `ansible-kubernetes-binding-read-model-v1.md`, `kubespray-inventory-plan-binding-v1.md`; `app/infrastructure_automation/README.md` and `docs/superpowers/plans/2026-12-16-kubespray-preregistration-trust.md` supply implementation-level boundaries.
- Review records and candidate versions in the original design are historical, not current execution grants. The 2026-12-18 bundle direction is documented here; reconcile the worker/deployment implementation under its own issue authority. Do not enable flags, execution, protected staging or production from this design document.

## Public source licensing and access authority

Operator decision: keep `OXY7O/kaori-operations` public as reusable **source** only. A public repository does not confer a reusable open-source license. Current `OXY7O/KAORI` `LICENSE` is the proprietary **KAORI INTERNAL USE LICENSE**. Rights-holder approval is required before introducing an Apache-2.0 (recommended for broad reusable community automation) or other license, accepting external contributions under a defined license, or copying KAORI proprietary source into the public repo. No license change is authorized by this design document.

Historical November source qualification checkpoint (not a current accepted pin or execution grant): public source security baseline: `OXY7O/kaori-operations#3` / Draft PR #4. Public Kubespray compatibility-only profile: `OXY7O/kaori-operations#5` / stacked Draft PR #6, pinned upstream `v2.32.0` at `9751ea6f63244e433a7a6263d9ecf381e57bb8e9`; `execution_enabled=false`, `mutation_authorized=false`. KAORI static Plan qualification: #4800 / Draft PR #4811. Then-current development-only read-only localhost Celery/Runner source: #4799 / Draft PR #4807. These review candidates are not admitted production capabilities and not evidence of real Kubernetes UAT.

Never place credential material, real inventory, private network topology, cluster kubeconfig, or runtime event artifacts in the public source repository. The secrets/inventory and operator RBAC authority remains external to Git, and an approved Kubernetes execution remains a separately governed `JobExecution` with independent provider read-back.
