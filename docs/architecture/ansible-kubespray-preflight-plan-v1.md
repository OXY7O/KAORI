# Ansible / Kubespray preflight & Plan — evidence-gated review contract (v1)

Authority: #556 → #4796 → #4799 → #4800. Downstream mutation: #4801; worker OS maintenance: #4802.

## Current implementation

The first implementation is a **read-only preflight readiness projection** inside Ansible Connection → Validation & Capabilities. It reads only committed IntegrationInstance and canonical JobExecution state. It does not run Ansible, probe hosts, generate an approved executable Plan, or authorize Kubernetes mutation.

**Dependency ownership (#4978):** `app/infrastructure_automation/kubernetes/committed_preflight.py` owns the single committed preflight projection used by Plan review, currentness, dispatch and the worker. The Ansible provider exposes the same implementation through its existing preflight interface. `source_policy.py` owns the reviewed immutable Git/version pins and the committed-source qualification decision; GitHub remains authoritative for Git objects and transport, while the Ansible service owns provider-facing source posture. Domain code must not import Integration provider modules. The application-scoped Ansible consumer port and the Automation-owned review projection use the same `KubesprayReviewContext` TypedDict from `app/common/kubespray_contracts.py`; the shared type does not perform provider calls, admit execution, or alter the committed review payload. The existing architecture-debt envelopes are unchanged, and the source, freshness, query-cap and final two blocked gates are preserved.

Source repository OXY7O/kaori-operations PR #6 is still an unmerged, non-executable candidate stacked on read-only source PR #2. A source-checked Git SHA is not evidence of qualified remote execution. The current worker is only the opt-in localhost read-only pilot (#4799).

A qualifying future remote worker must commit a JobExecution with integration_type=configuration_automation; exact connection ID; job_type=infrastructure_automation; operation=automation_kubespray_host_preflight; result_type=automation_kubespray_host_preflight_v1; status=succeeded; completion within 15 minutes; and exact registered Git repository/revision plus verified worker and self-managed-existing-host scope. The browser cannot submit attestation flags.

## Ten independent gates

| Gate | Evidence required | Missing/unknown |
|---|---|---|
| Immutable Git Source | Reviewed commit/versions | Blocked |
| Self-managed Target Scope | Authorized non-production existing Linux hosts | Blocked |
| Source & EE | Trusted pinned image/source provenance | Blocked |
| Host & Privilege | SSH host keys, credential reference, privilege admission | Blocked |
| OS & Capacity | Observed distro/kernel, CPU/RAM/disk and package manager | Blocked |
| CIDR & Network | Pod/Service/host network overlap and required ports | Blocked |
| DNS & Clock | Resolved DNS and synchronized time | Blocked |
| Topology & CRI/CNI | Control-plane/etcd quorum, endpoint and CNI/CRI | Blocked |
| Worker & Inventory | Admitted queue/exact immutable inventory | Blocked |
| Plan & Approval | Immutable plan fingerprint, maker/checker and active change window | Blocked |

Only the first **eight non-mutating evidence gates** may be satisfied by a fresh, trusted, source-bound worker observation; at that point the state is **Ready for Review**, never Ready to Execute. Worker-provided fields such as `worker_execution_admitted` or `maker_checker_approval_verified` are **ignored** for the final two gates. KAORI execution/credential authority, an immutable Plan, independent maker/checker decision and a current change window must be verified from their own committed records. An embedded declaration of attestation inside JobExecution is not a substitute for a signed execution envelope. Until those owners are implemented, the last two gates deliberately remain Blocked.

## Delivery sequence

1. #4799: qualified host identity, trusted SSH transport and read-only remote facts.
2. #4800: evidence-backed preflight/Plan, stale evidence rejection, immutable intent fingerprint and no mutation.
3. #4801: independent maker/checker approval + maintenance window, dedicated worker + pinned EE/source, exact target lock, native Kubespray execution, independent Kubernetes API verification and canonical Cluster evidence.
4. #4802: worker OS patch (separate cordon/drain/reboot/readback admission).
5. Subsequent scoped workstreams: cluster scaling, version/component upgrades and controlled backup/recovery.

No Flask-request SSH, arbitrary playbooks, raw secrets in broker/jobs, optimistic success from Runner rc, unmanaged Kubernetes source mutation, or production execution under this issue.

## Required real-host UAT before provisioning

Explicit disposable non-production hosts, source PR admission, target authorization, host-key trust, credential reference, signed EE provenance, cluster network/topology compatibility, privileged operation policy, independent human approval and change window, automation worker, and observed Kubernetes API postconditions.

## Focused Dev Container checks (NOT RUN in GitHub connector session)

- Ruff check and format on changed Python paths.
- djlint check on changed Jinja templates.
- pytest focused on test_ansible_kubespray_preflight.py and existing Ansible rendered detail/source-posture contracts.
- Existing verify_ui_reuse.py and verify_ui_style.py.
- Browser Visual QA: 10 gates, blocked default, light/dark/responsive, keyboard reading order, no remote reads or mutation controls.

Official Developer Check, Full Admission, host UAT and Human Acceptance remain separate; no staging/main promotion without those gates.

## Review evidence versus execution governance presentation (#5153)

The existing ten Kubespray gates have two independent meanings. The first **eight** qualify committed read-only source and trusted host evidence, while the final **two** belong to independent execution-worker/inventory admission and maker/checker approval plus maintenance window. The Ansible Validation & Capabilities workspace displays `Review Evidence N/8` and `Execution Governance 0/2` separately, preserves the original ten-gate status, and identifies the first missing requirement from the exact canonical gate sequence. Gate reasons are source-controlled, not copied from operator form data or generated using live SSH/Kubernetes reads. A `Ready for Review` eight-gate posture still means infrastructure mutation is blocked.

The existing shared `info_tip` Guide clarifies that a current review-only Plan is a canonical JobExecution artifact, not an executable plan, approval token, or assertion of Kubernetes API health. Source-only, stale, failed and newer in-flight host preflight retain the blocked state with a next review prerequisite; even simulated valid worker evidence always retains execution governance blocked. The action guard, default pagination 5, four-tab navigation, all provider trust boundaries and downstream #4801 authority remain unchanged. Check Ruff/djlint/pytest and browser light/dark/mobile semantics on the exact candidate before admission.

## Additional execution-compatibility authority (#5156)

Before offering a review-only Plan, the Ansible Validation workspace also evaluates the source-defined `kubernetes_lifecycle` execution compatibility matrix independently of the annual KAORI five-year Kubernetes API support policy. The exact candidate Kubespray source/version/Ansible toolchain/OS remain governed by the approved source and static preflight. Only currently supported, exact-version, source-checked, EE digest-referenced and preflight-qualified evidence can show **Review Only**. Provision, Verify, Scale, Upgrade, Node Maintenance and Recovery remain blocked until their own operation and non-production mutation authority exists. The matrix does not turn a `current` Kubernetes API version, source registration or a worker assertion into permission to Run.

## Committed host-registry freshness guard (#5163)

The canonical committed preflight reader additionally requires a worker-owned `host_registry_fingerprint` equal to the current scoped KAORI host-registry intent and an exact match of all three observed asset IDs, roles, addresses and SSH ports. It reads at most four active assignments (three pilot members plus one overflow sentinel) and never falls back to an older attempt. Missing binding, changed identity, role, endpoint or membership blocks review, including dispatch, worker materialization and Plan currentness consumers of the committed reader. Only a digest is required in the attested binding; no new persistence or approval authority is introduced. This is a registry-freshness increment, not credential-version/SSH-trust admission, immutable Plan schema completion or remote worker attestation production. The remote producer remains separately gated under #5162/#4799/#5066, and both execution-governance gates remain blocked.

## Exact dispatch and committed access evidence fence (#5163)

The committed preflight reader requalifies all three exact current host memberships and their existing reference-only `AutomationHostAccessBinding` records, including current observed Vault representation/version and host revision. It hashes only canonical member references and collection commit generation into an opaque, order-independent `host_access_fingerprint`. This must equal the separately trusted worker's attested aggregate; an absent, stale, rotated or mismatched reference blocks review. The registry fingerprint and execution-environment identity must also match. Metadata correlation never proves credential-use policy or SSH trust: the independent worker producer, typed credential authority and target authorization remain gated by #5162/#4799/#5066. A newer wrong-queue or malformed attempt cannot resurrect older evidence.

Plan summary and fingerprint include the registry and host-access digests. Dispatch freezes the same fields in the canonical JobExecution parameter fingerprint. The worker must match its own task/job/connection envelope and the exact queued parameter fingerprint before materializing and after its final evidence checkpoint. Currentness likewise compares the original dispatch fingerprint and rebuilt summary; earlier artifacts missing the new mandatory fields fail closed. This remains DB-only review material, not an approved Run, and neither dispatch nor worker invokes a provider. Existing 8+2 preflight and Violet review UI are retained. PostgreSQL concurrency, remote worker producer, independent credential-use authorization, maker/checker/window and actual provisioning remain separate acceptance requirements.

### Persisted integration and freshness

The #5180 SQLite fixture is reused to record the actual three governed metadata bindings and audit events. Repeated readback must produce the same order-independent digest; changes to host revision, pinned version, destroyed version, missing binding or disabled source block, and a new collection generation changes the digest. ORM reads refresh previously loaded records, and the worker refreshes its request and source records after the canonical progress checkpoint. This is readback freshness, not a transaction-wide execution lock or proof of remote SSH; the independent execution boundary still must take a bounded target lock and revalidate. PostgreSQL concurrency/UAT remain separate.

The currentness projection retains the existing eight-plus-two gate presentation and identifies inventory/access drift or source/EE drift as a sanitized blocker, rather than misrepresenting it as a successful preflight or exposing Secret metadata. Plan target projection and the repeated dispatch qualification use named, shared validation boundaries within the existing Code Health limits; no debt allowance is changed.


### Governed Plan acknowledgement candidate (#4800/#4801)

The local review-lane acknowledgement service follows the existing canonical
AuditEvent approval pattern used by Kubernetes Tenant release handoff. It
does not duplicate the immutable Plan JobExecution or create a separate
permission system. It requires an explicitly enabled local security review
transaction, exact current latest Plan, actual canonical connection and
three registered hosts, and distinct Plan requester/checker with current
explicit integrations.manage, inventory.view and jobs.execute permissions.
This permission combination is a proposal for review, not mutation authority.

The acknowledgement pins the Plan job ID, Plan fingerprint, source/EE,
inventory/registry/access digests, maker/checker, bounded UTC maintenance
window (candidate maximum two hours), opaque change reference and expiry
(the earlier of Plan expiry and window end). The window must begin before
the Plan expires; execution admission remains blocked. The writer takes the
existing canonical transaction-scoped job resource locks for the exact
connection and all three host identities and refreshes the locked records
before appending mandatory AuditEvent. It rejects duplicate acknowledgement,
a live overlapping acknowledgement for the connection and same-Plan
reactivation after revocation. Latest acknowledgement readback requalifies
the Plan, actors, active window and exact record. Revocation appends an audit
event without requiring stale source/preflight to become healthy again.

No public writer, mutation job, long-lived Run lease or Kubernetes execution
is introduced. A separate independently admitted runtime must establish
cross-connection conflicting Run prevention for the entire worker lifetime,
fresh signed source/EE, operation-specific credentials, native preflight and
actual target mutation authorization. The last two preflight governance gates
remain blocked; do not mark either ready from this candidate acknowledgement.
Native PostgreSQL concurrency, independent Access review and UAT remain open.


### Independent pilot Kubernetes API readback candidate (#4801)

The independent native readback adapter accepts an internally selected
canonical KubernetesConnection with strict TLS, exact registered HTTPS
server, a separately established kube-system namespace UID and expected
three node identities derived from immutable Plan/inventory. Runner success
or a Runner-supplied kubeconfig/identity is not sufficient. It reuses the
existing container-orchestrator Integration Kernel client, makes bounded
GET-only observations of version, API /readyz and /readyz/etcd, the exact
unpaginated three-node set (names, internal IPv4, role, unique native UID,
Ready/no pressure/no cordon), fixed control-plane mirror pods and fully
available CoreDNS deployment. It rechecks namespace identity, nodes and
API/etcd endpoint health before returning only sanitized correlation
fingerprints and observation time. No raw endpoint, node addresses or
provider credentials are returned in the committed summary.

The expected namespace UID must come from independent target/cluster
authority, not from the same observation or Runner result. The fixed
component names and CoreDNS deployment are candidate postconditions to
qualify against the actual admitted Kubespray source. API etcd readiness
is not direct etcd quorum/backup/restore evidence; CNI/CRI and full
provisioning remain unverified. The adapter does not register a Cluster,
persist NodeInventory, create IntegrationBinding, dispatch a verification
job, mutate infrastructure or mark a Run successful. These downstream
steps require admitted Run provenance, separately authorized readback,
canonical cluster registration/inventory synchronization and binding,
and controlled native UAT. Synthetic SDK regressions are not native UAT.


### Durable pilot target exclusion (#4801)

The local review reservation service extends the existing Plan acknowledgement
with a database-enforced persistent exclusion. One immutable Plan JobExecution
owns seven unique active resource claims: one connection, three canonical
host IDs, and three SHA-256 endpoint-address references. Endpoint exclusions
are deliberately global and conservative across environments; overlapping
RFC1918 address spaces require a future independently qualified network
identity model, not silent bypass. All claims and the reservation AuditEvent
commit in a single PostgreSQL transaction under canonical resource locks.
A conflicting active claim or prior reservation of the same Plan denies
the entire request. The reservation persists across transaction exit,
worker restart and Plan expiry.

The internal review-only maker release requires exact reservation identity,
all seven active claims, current explicit permissions, original maker and no
child JobExecution of the Plan. It retains released records and appends
mandatory audit. No timer, retry, cancellation or generic stale-job
recovery removes claims. The migration starts empty and refuses downgrade
when reservation history exists. The canonical JobExecution retention domain
excludes Plans referenced by any target claim, including released history,
and their direct child JobExecutions from archive selection and cleanup.
Otherwise deleting the child could make an attempted Run appear to be a
never-dispatched Plan to the review release service. Cleanup locks both
candidate rows and their parent rows in ID order, then rechecks claims in
a separate statement under READ COMMITTED. Lock-only parents are not
added to the verified archive deletion set. If a claim appears after
archive selection, cleanup preserves the Plan and its child history; the
existing partial-cleanup reporting remains authoritative. The restrictive
Plan FK stays as a final database safeguard; no claim is removed by retention.
Future Run admission must retain immutable parent correlation and lock the
Plan before creating the child; terminal status alone never permits release.
The review-lane regression uses synthetic SQLite data; native PostgreSQL
concurrency and migration validation remain pending.

This service does not establish Run admission, freeze every provider or connection change,
start a worker or approve a mutation. Future admitted worker integration
must revalidate inventory/source/access, atomically associate the exact
claims with a one-attempt canonical Run, guard every competing infrastructure
operation, and replace the review-release path with independently verified
terminal/recovery reconciliation. Normal host registry/enrollment/assignment/edit/retirement writers now
use the same resource keys and reject active claims before persistence.
The existing Ansible source revalidation writer now refreshes and locks
the canonical connection, then acquires its shared reservation resource
lock before writing. Positive source refresh is denied during an active
reservation and if the committed source identity or evidence changed.
A failed Git source revalidation for the same pinned identity may still
invalidate committed evidence, even during a reservation; it never clears
the claims or grants execution authority. Security credential/issuer and
SSH trust revocation remain independently available. The existing source
route reports a sanitized warning on conflict; no successful refresh is
reported for a denied write. New immutable source-only connections remain
separate identities. Future connection edit/enable/delete writers and Run
admission must use the same resource guard; none is introduced here.
The new reservation is not an execution lease or a third approval channel.
No default opt-in or route is added. Synthetic schema/uniqueness tests
are not PostgreSQL concurrency or native host acceptance.


### Canonical transaction-owned job creation (#4801)

The existing Jobs & Executions service now stages a canonical JobExecution
and initial subscriber using the same deduplication, quota and resource
admission implementation as the normal create-or-attach path. The new
transaction-owned primitive flushes without committing or dispatching,
so a future separately admitted Run writer can persist a child Plan
correlation, exact claim adoption and mandatory Activity Audit atomically.
It returns existing active jobs without attaching or committing; an
exclusive Run writer must reject that outcome. The owning domain must lock
the exact parent, revalidate operation-specific mutation authorization,
source/EE, current Plan and seven claims, then commit before dispatch.
No Run writer, broker dispatch, mutation authorization, or automatic
reservation release is enabled by this generic persistence change.


### Durable reservation adoption correlation (#4801)

A single canonical association records one reservation, one Plan and one
child Run; unique constraints independently prohibit reuse of each identity,
and restrictive foreign keys preserve both JobExecution records. Adoption
does not release or replace any of the seven claims. The internal locking
helper resolves the exact current acknowledgement and seven active claims
under the existing canonical Plan/resource locks. The staging helper
accepts a qualified JobCreationSpec, not an existing child identity.
It locks the reservation, rejects competing children before staging,
requires a newly created one-attempt canonical child and fingerprinted
reservation/Plan payload, and flushes the child, subscriber, association
and mandatory AuditEvent without a commit. Caller-supplied task IDs and
mismatched payloads are denied. The fixed candidate Run operation is
`automation_kubespray_apply`. The future domain writer must independently
authorize the actual operation, call this combined staging boundary, and
commit or roll back all records atomically before any broker dispatch.
The isolated SQLite persistence regression exercises commit and rollback
with synthetic Plan qualification; PostgreSQL lock behavior remains
unverified.
Review acknowledgement remains non-authorizing; no caller, task, broker
or operation permission is enabled by this change.

Review release locks the Plan before the claims and refuses any adoption
or child, even if terminal. Generic retention excludes adopted Runs even
if the parent reference is missing, and the restrictive FK is a final
safeguard. No automatic terminal release or recovery retry is introduced.
Recovery still requires independent provider reconciliation, an explicitly
authorized disposition and durable audit; retain claims when outcome is
unknown. Migration begins empty and downgrade refuses populated history.


### Domain-owned mutation lifecycle fence (#4801)

The canonical operation identity `automation_kubespray_apply` is shared
with Jobs & Executions. Generic job start, terminal success/failure,
retry and cancellation services reject it; generic cancellation capability
is false even while queued. The stale-job reconciler excludes it before
any broker revoke, status change, or active deduplication slot release.
A lost heartbeat, cancellation timeout, runner rc or generic job error
cannot prove a remote mutation stopped or that the cluster is safe.
Existing non-mutation jobs retain their canonical lifecycle behavior.
The future admitted automation worker must supply a domain-owned
transactional start/terminal writer and an independently authorized
recovery disposition; unresolved jobs and seven target claims remain
held. No mutation execution, automatic retry, recovery release, or
independent native verification is enabled by this change.


### Committed recovery hold (#4801)

The internal local-security-review recovery service records an unresolved
adopted Run with a distinct currently permissioned recovery owner, using
historical Plan and immutable payload correlation plus all seven retained
claims. Plan expiry or source drift does not prevent recording recovery
evidence for an already adopted Run. Staleness derives from the canonical
configured queue, heartbeat or cancellation deadlines, not user input.
A hold updates the canonical result summary and progress message and
commits the mandatory sanitized Activity Audit in the same transaction.
It never changes job status, attempt, heartbeat, active deduplication,
immutable payload or target claims. Duplicate holds fail closed; no
worker cessation, provisioning success, cancellation or release is inferred.
Generic progress writes are also fenced for the fixed Apply operation
because they modify the fingerprinted payload. The local review helper is
not a worker start permit, terminal writer, public route, release service
or substitute for independent provider reconciliation. No broker or
provider is invoked.


### Independent runtime and DNS endpoint API evidence (#4801)

The existing canonical Kubernetes client now exposes DiscoveryV1 for the
read-only pilot observer. The observer requires Linux kubelet-reported
versions matching the pinned Kubernetes minor, a bounded nonempty
container-runtime version and the exact observed node set. It correlates
the candidate CoreDNS deployment with the `kube-dns` ClusterIP Service,
TCP/UDP DNS ports, bounded unpaginated IPv4 EndpointSlices owned by that
Service, unique Ready nonterminating CoreDNS Pod targets and exact expected
node placement. Endpoint count must match the fully available deployment.
Node runtime, DNS endpoint identity and core component health are reread
before returning v2 redacted fingerprints. No node addresses, runtime
strings or endpoint addresses are persisted in the summary. These are API
reported observations, not native CRI/CNI functionality, DNS query
success, direct etcd quorum, admitted source compatibility or provisioning
acceptance. The fixed DNS service/deployment assumptions remain subject to
the admitted source and native UAT; no cluster registration, Run terminal
transition or reservation release follows from this adapter.


Generic canonical job creation/dispatch must not accept the protected
Apply operation, even if a caller supplies a task or valid queue. Only
the future admitted domain-specific writer may stage the child with
reservation adoption and independent authority in one transaction.
No generic attach, worker inspection or broker side effect is permitted
for this operation. Transaction persistence tests use a disposable
in-memory SQLite schema, not the configured testing database.

## Provider operation composition (#6035)

Infrastructure Automation owns the canonical inventory document, source/host intent,
parser checks, historical receipt and independent readback policy. Exact local provider
selection, HTTPS/CA, cluster and inspection-token checks, and immutable KV v2 CAS/readback
remain in the Secrets & PKI provider adapter. The application composes only the bounded
inventory operation, metadata-only deployment resolver and Kubernetes client builder
before worker initialization. Missing composition fails closed. A Plan resolves an
exact provider without native I/O; the observed document is requalified before committing
its receipt. No raw transport, execution authority, or provider fallback is exposed by the
inventory operation handle.

### Passive technical network candidate (#4800, #5163)

The separately qualified technical source profile v2 is recorded by
OXY7O/kaori-operations PR #15; the disabled passive collector is proposed
in PR #16. The existing partial facts v1 operation, historical JobExecution
projection and canonical eight-plus-two gates remain unchanged.

The pure `technical_network_observation.assess_passive_network` candidate
consumes the exact three canonical registered asset/IPv4 references and
normalized per-host observed address/prefix and route records. It requires
distinct canonical asset identities and endpoints, exact host membership,
bounded complete observed lists, canonical private IPv4 cluster CIDRs,
non-default route evidence for the intended endpoint, and no duplicated
addresses across hosts. Missing, malformed, cross-host, incomplete or
extra-field observations remain Unknown. Any observed interface or route
overlap with pod/service networks blocks. A successful assessment returns
`observed_nonoverlap` only, never network reachability, trust, clock,
privilege, full preflight, Plan or execution authorization; the output
does not contain raw host addresses or networks.

This is an unwired, deterministic evidence evaluator. The future signed
canonical collector/worker boundary must derive its inputs from exact
committed inventory and trusted scoped native observations; callers and
browser JSON cannot attest those inputs. Source/EE qualification,
collector currentness, DNS/clock/required ports, privilege and CRI/CNI
qualification, independent decision and canonical commit remain separate.
No provider calls, JobExecution writes, gate changes, repin, deployment
or real-host qualification is introduced by this candidate.


The subsequent candidate adds prospective topology and protocol intent
(patch 1.36.4, containerd, Calico VXLAN, IPVS, single host-etcd member,
exact registered control-plane endpoint), pure bounded clock assessment
against independently captured reference windows, and redacted local
systemd/cgroup/swap/resolver/socket/kernel-prerequisite observations.
Unloaded but indexed kernel modules and active swap become prospective
Plan-review findings, not arbitrary incompatibility or permission to change
the host. A clock sync indication alone does not qualify time; the entire
independent reference bracket must fall inside the proposed limit. UDP
VXLAN requirements are distinct from TCP service paths; a local occupied
port or refused preinstall connection does not prove reachability.

The separate `RemoteTechnicalStream` collects precisely the two fixed
source modules for each exact three-host alias, requires an unchanged
two-task recap, rejects malformed/missing/extra/cross-target and duplicate
events, and retains normalized private observations in immutable canonical bytes;
projection access returns fresh copies. Unknown
observations remain Unknown; the result always declares full preflight,
execution and mutation false. The old facts v1 stream and canonical gate
projection are unchanged. Actual isolated network-disabled Runner with
three synthetic localhost aliases qualified the event schema and serial
stream only, not three distinct remote hosts or signed evidence custody.

Remaining work: exact source/EE qualification of the extended source
candidate; a signed one-attempt technical result with independent reference
clock, DNS and role/protocol path evidence, privileged-identity policy,
current source/inventory/trust and Plan handoff. Do not infer those facts
from local resolver configuration, socket occupancy, effective UID,
prospective topology, module indexes or a successful Runner recap.
No provider read or live authority change is introduced by this draft.

### Signed technical partial result and canonical staging candidate

Operations #17 is accepted source-only at
`fe075943866c9362d226408dc9001905c6d75e24`. The technical source reviewer
binds eight exact blobs, the separate v3 operation, profile and policy;
it reads raw regular-file bytes and stages only the verified allowlist in
a temporary private directory. The historic v1 facts pin remains unchanged.
Source review and snapshot are explicitly non-authorizing.

The technical result binding is separate from facts v1 and the future full
preflight operation. It binds the exact Development connection, actor,
job and one-attempt nonce, independently scoped runtime/worker/source,
registry/access/trust, provider inventory-store receipt, policy/profile,
EE and canonical private target context including endpoints, CIDRs,
prospective topology and explicitly approved DNS requirements.
The technical public result-key receipt has a distinct schema/purpose and
exact binding; it cannot be transferred from the historical facts key.
The private signed envelope is bounded to the independently supplied
attempt window (maximum 90 seconds, not an extension of measurement
freshness). No key is created or selected by this adapter. Raw private
observations are never persisted in its redacted candidate summary.

Clock, DNS, network path policy and privilege witnesses use distinct
purpose-specific independently verified public keys and match the exact
signed result fingerprint/context and current attempt. The result signer,
receipt root or another witness cannot satisfy a distinct witness role.
An independently synchronized clock reference must cover the entire
bounded observation interval; DNS names must come from an independently
approved exact policy, network witnesses cover the exact prospective
role/protocol pairs, and privilege policy matches observed UID/access
scope. A signature and native proof reference are not by themselves
producer admission, actual network service health, privilege execution,
or verification of the witness's underlying policy. Unknown remains
explicit. The candidate verifier does not perform DNS lookups, open a
socket or request elevated access.

A separate private PostgreSQL staging candidate accepts only an already
running one-attempt `automation_kubespray_technical_observations` job
with exact parameter binding. It requires caller-owned clean read-committed
transaction and independently read current authority, locks the exact job,
stages mandatory audit and rechecks authority/result before terminalizing
only as `partially_succeeded`, result
`automation_kubespray_technical_observations_v1`; concurrent consumption
must have one durable winner. It does not register that operation or
authorize a caller. Existing full-preflight reader still excludes it.
No full preflight, remote cessation, runtime attestation, execution or
mutation is inferred from this partial result.

Before any live technical run, implement/admit the actual canonical scope
reader and one-time dispatch/key/receipt producers, including independently
verified DNS, role/protocol network policy, privileged identity and clock
reference. A future single full technical attempt must also collect fresh
OS/capacity using bounded reviewed facts and prove its exact source/EE,
canonical provider inventory/readback and currentness without repurposing
the historical facts JobExecution. Only a complete independently qualified
result may be introduced to the existing eight-gate full-preflight contract
and then the immutable review-only Plan. Both governance gates and Apply
remain independent. No live runtime or gate changes are introduced here.

### Same-attempt combined technical observations (candidate)

The combined source is separate from previous facts-only and passive observation
sources. The fixed serial batch collects setup, network/clock/identity
observations, and operating-system prerequisites for each canonical member.
The private stream joins both normalized results by the same alias, asset,
role, and observed effective UID, requires three unchanged successes per member
and a complete zero-change recap, rejects missing root capacity, and discards
results on failure or cancellation. Historical facts cannot be inserted as
fresh observations. A network-disabled container may not report its overlay
root in Ansible mount facts; that environment is an explicit negative test,
not permission to fill absent real host facts.

No key issuance, runtime dispatch, or full result gate is connected by this
candidate. The subsequent integration must bind the accepted combined source
revision, a separately scoped one-time authority and signed joined result,
with independent current clock, DNS, network-path policy, and privileged
identity evidence. Connect through the existing KAORI controller and worker,
not by asking an operator to run each source or review step from a terminal.
Keep the immutable Plan unavailable until canonical full preflight evidence is
committed. Routine UI operations should present a single clear progress
state, an actionable sanitized failure, and require only the actual scoped
authorization boundary; no repeated sign-in or proof renewals for source work.

The accepted combined source is Operations commit 2acdce2bafd68ea8a63e806fa21909251a412aa8
and its exact eight-file review fingerprint is
1bf2b09e80e1a3b9410bcf9d73fa90abe502281852512a0cc332ef0758c8e953.
It remains disabled. Distinct worker-local key offer, independent reviewer
start proof, receipt, combined result and independent witness schemas bind
one job/actor/attempt/source, retain the 90-second attempt window, and reject
prior facts and v3 authority. A private target context reader rederives
membership, receipt and access prerequisites using the existing locked
canonical scope, without repinning the inventory source. The transaction
consumer rechecks that context and reviewer proof before and after audit,
and stores only a redacted partial result; generic job creation and
lifecycle are reserved. No canonical live key issuer, combined material
broker appointment, qualified native independent observer, or dispatch
entrypoint is included. A prospective network-policy observation is not
live port reachability; a privilege eligibility witness is not Apply
authority. The old full gate remains unchanged until the actual independently
admitted producer and canonical full result contract are reviewed.

#### Source-only controller and worker continuity

The private controller now binds admission consumption and queue time to the
same verified one-use attempt, stages an inert job, then validates the distinct
worker-local result-key offer and independent reviewer start. The exact v4
credential replacement is separately signed and atomically replaces only the
six reviewed revisions; old facts grants cannot be selected as v4 grants.
Post-replacement canonical readback and the one-use committed material marker
are required before an operation-specific, nonce-bound physical broker proof.
The broker uses the existing exact-version native reader only within this
separate proof boundary, and the isolated worker adapter requires the accepted
source and fixed technical group, private ephemeral SSH files, and supervised
Runner. The result transaction must re-read the current material marker and
the exact worker/start binding before and after audit, not re-evaluate the
superseded local credential as though it were still active. It remains a
partial technical result. No runtime entrypoint, deployment, native producer
identity provisioning, remote access or Full Preflight admission is included.

Disposable PostgreSQL qualification exercises the actual transaction owners
with synthetic upstream authority/readback, not live X300 credentials or
independent provider evidence. Native clock, DNS, prospective network policy
and privilege witness producer integration, real native broker/worker handoff,
canonical full-result contract, and single-operation UI qualification remain
separate prerequisites for any live candidate. Unknown evidence must not be
reported as verified. Existing live facts evidence and the existing full gate
remain unchanged.

#### Single-operation presentation and interaction acceptance

Plans retains one Remote Preflight evidence card and its existing record detail
modal. A recorded combined attempt takes precedence over historical facts:
pending, expired/incomplete, unqualified and partial-result states are distinct.
The latest attempt never silently falls back to an older successful result.
The result view contains only host counts, remaining check labels, and one
contextual next step; internal proofs, IDs and raw host observations are not
rendered. It is permission-scoped historical evidence, not a Run entrypoint,
current readiness, or permission to generate a Plan. Existing historical
facts remain explicitly partial if no combined attempt exists.

Release acceptance in #5172 and #6463 remains mandatory: normal work is
Register Connection → Prepare Inventory → Configure Access → Run Preflight →
Review Plan → Approve & Apply → Verify & Register. Keep protected signatures,
broker operations, measurements and evidence collection internal. Add no daily
CLI or extra sign-outs; preserve valid session/progress through refresh and
interruption, and use same-account in-context identity confirmation only when
the existing authority actually requires it. A failed/expired component must
name the next eligible action and keep verified evidence; never silently retry
or bypass a required decision. Validate real desktop/mobile, light/dark,
keyboard focus and Escape, loading/toast and recovery on the exact admitted
candidate before requesting Human UAT. Rendered contracts and synthetic
transaction tests do not establish that browser/native acceptance.

#### One bounded private parent and result owner

The source-only combined parent now sequences one admission, independently
signed exact local worker creation, worker start, reviewed six-revision
replacement, committed material marker, single read-only collection, signed
local removal, and partial result commit. Every owner write is followed by
exact current readback. Refused, expired, unverified or ambiguous outcomes
stop; an ambiguous owner response is reconciliation-required, never a retry.
The parent attempts cleanup once for its exact launch reservation even when
collection or a later owner fails. Local removal is a separate v4 observation
signed by the independently appointed observer and bound to the exact job,
worker offer, container identity, image and attempt. Protected result owner
rechecks both lifecycle signatures, independently current material/start
and result before/after audit; only a redacted local-removal reference is
persisted. Local removal does not assert remote cessation or Full Preflight.

Disposable PostgreSQL parent tests exercise actual staged owners and signed
synthetic transport, including committed-but-unverified admission/material/
result outcomes, foreign launch, readback loss, collection refusal, and
owner-side removal tampering. Native deployment-owned transport and actual
independent lifecycle/event captures are still not registered. The UI must
not expose a Run until those owners and the full evidence contract are
qualified with realistic end-to-end native tests.

For a still-valid local Plan participant whose decision assurance is stale,
the Plan modal now offers **Confirm Identity**, not an instruction to sign out.
The existing same-account password/MFA flow retains the current session until
the required factors succeed, binds the exact connection and immutable Plan
fingerprint, and returns to that same Plan modal. Foreign accounts, ambiguous
issuer/Plan contexts, changed authentication generation, unapproved identity
sources, and arbitrary return targets are refused. A genuinely expired session
uses ordinary sign-in with the fixed safe return. The Plan decision itself
still needs its existing permission, recent assurance, CSRF and explicit
acknowledge/revoke action; identity confirmation does not approve it. Live
browser and actual independent reviewer UAT remain required.

#### Protected v4 wire, native lifecycle and public pinset

The fixed v4 worker pipe now has canonical bounded intake/start/material/
nonce-proof/result frames, with independent signature and exact owner
record readbacks. The material packet selects only the locked enrolled
version, re-resolves the native deployment from its protected public mount,
and rejects wrong source, offer, replacement, marker, host, signer, expiry
or nonce. The worker local result key and raw material never cross the
pipe. The distinct v4 immutable launch contract uses a separate combined
source volume and public attempt-authority mount; it has no old facts
command fallback. Native launch observation now requires both the exact
pre-start created container and the independently re-observed running
worker offer in the still-closed exact gate; cleanup requires fresh exact
local absence of worker and gate. Source-only observer replay tests
exercise drift and no remote-cessation inference.

The native automated reviewer is a separate purpose key from the two
native decision authority roots representing the independently approved
request. Observer, decision admission, decision transition, reviewer and
result-root pins are distinct. The public authority reader re-derives
them from the registered deployment appointment, existing installed
runtime purpose pins and fixed read-only root files; it never accepts
keys from the worker packet. The mounted signed evidence and original
consumption record must exactly match and be re-read unchanged. The
source-only PID1 worker entrypoint now requires exact protected public
mounts, selected execution environment, non-root namespace, and the original
consumed attempt deadline. It has no facts v1 fallback. The dedicated
canonical v4 request and independent acknowledgment are recorded in the
existing protected job audit, distinct from old facts v1. A withdrawn,
expired, drifting or foreign request refuses every subsequent controller
phase; request/acknowledgment idempotency does not extend deadlines.
Native decision candidates are bound to the current exact request, paired
authenticated observer/provenance, installed distinct role roots, and
fixed-purpose native custody policy. The writer requires an independent
reviewer proof of the exact current owner readback and publishes the three
public authority files once, atomically under the per-attempt nonce.
An uncertain write is reconciliation-required or published-unverified,
never rewritten or retried. Synthetic role and isolated filesystem/
PostgreSQL tests do not establish native deployment registration.

The protected role launcher now has separate, fixed v4 request-read and
admission-owner operations. The network-disabled appointed reviewer signs
only the canonical exact request fingerprint or typed signed admission input;
it never receives the application DB or custody key. The DB-only role derives
the maker and checker from actual current locked audit records, independently
reads the accepted disabled source and installed public roots, and returns
a bounded canonical request projection after two equal readbacks and rollback.
The projected inventory source revision is re-correlated to the canonical
target authority reference; altering it without the original target is refused.
The admission owner independently consumes the one-use measurement, stages
only an inert queued job, verifies the exact marker before committing, and
re-reads the committed marker in a new transaction. The last precommit check
preserves measurement freshness; existing attempt readback uses the original
consumed time and bounded attempt expiry. Transport or commit uncertainty
requires reconciliation, never a second dispatch. The role source entrypoints
and isolated DB tests are not a deployed native role qualification.

The v4 observed-start record now durably includes the signed exact local
reservation, task/nonce, container identity/image, locally generated offer
and capture reference. Start still requires an independently observed
created/running-closed worker and an initial five-second handshake. Later
owner reads verify the exact original capture and consumed timestamp instead
of treating an expired observation as current liveness. Replacement/material/
result may not substitute a different valid capture; the removal owner
requires the created proof to equal the committed start observation, even
when a different proof is correctly signed. Start owner uses the
same verified one-time transaction and reconciliation policy as admission;
a separate fixed reviewer proof binds the entire start request.

The v4 result-key receipt candidate is re-derived from that same current
consumed attempt, exact independent closed-launch observation, selected EE
pin and worker-origin offer. The network-disabled reviewer authorizes only
that candidate, and measurement-purpose custody verifies its native installed
key before and after a single fixed signature. A prepared role pair handshake
accepts exactly one authorization, three fresh current-attempt challenges
and one reviewer start, each linked to the actual protected DB owner readback.
The roles can prewarm before signing; no token or private key use before the
exact qualified request. A failed post-sign readback does not permit another
signature. Source role mounts and synthetic paired transport are tested;
actual isolated native container observations and prewarmed DB-owner role
dispatch remain to be qualified with realistic five-second handshake timing.
We do not extend the original 60-second measurement/90-second attempt bound
to compensate for role startup.

The source-level post-start owner transport now carries the exact committed
start/launch into independent six-revision replacement review/authorization,
the one-use metadata-only material marker/plan, and signed result closure.
A single bound post-start client obtains an independently current review,
uses the appointed reviewer to sign the exact replacement statement, and
reads each committed marker before the next phase. It never reads SSH key
material. The terminal owner independently re-derives the signed partial
result from the exact durable completion, original launch and removal,
start/replacement/material markers and audit notification. Historical
terminal readback can reconcile the exact completion after attempt expiry
without reopening material or extending authority.

The prepared v4 DB/reviewer session is bound once to an actual canonical
request projection, one consumed attempt and one launch reservation. It
accepts only fixed phase-scoped proof/read/write frames, rejects duplicate
nonces/writes and cross-attempt/launch drift, and retires on unverified
write. Its separate bounded private pipe supports the nested typed result
frames without increasing legacy pipe limits. An independent exact daemon
inspection contract covers all four prepared reviewer/owner/key-reviewer/
measurement-custody role configurations. The disposable native CREATED-role
inspection fixture checks all four actual Docker daemon rows with synthetic
empty authority mounts, fixture-only volume remap and an internal network.
It never starts a role or accesses installed authority; exact cleanup is
required. Synthetic tests carry the complete
prepared role-pair through the actual disposable application database, exact
six revision writes, metadata marker, and partial result readback.

The source-level host supervisor now creates four fixed role containers,
independently inspects their exact CREATED and RUNNING configuration and
reservation identity, validates each typed readiness packet, and holds one
private bounded session for each. It exchanges exact current owner/reviewer
and result-key frames without a cold-start fallback. The key exchange also
caps each owner round-trip by the original five-second handshake deadline;
prewarming never grants or lengthens that authority. Unused key roles can
retire via an exact no-signing finish handshake; after a terminal result the
role is closed to all additional operations and accepts only its finish
acknowledgment. Exact stopped-state daemon readback and labelled-ID removal
are required; unknown or drifting identities are preserved for reconciliation.
Native fresh-interpreter tests detected and removed a real bootstrap cycle:
the UI's result posture uses the dependency-light canonical result type
rather than importing the full transaction owner at app initialization.

The actual disposable group fixture starts all four production role
entrypoints with only generated synthetic appointment/keys and protected
fixture startup data, on an internal network with **no** DB or OpenBao
endpoint. CREATED 4/4, RUNNING readiness 4/4 (10.833 seconds for the measured
create/prewarm), an independently verified synthetic reviewer scope proof,
and exact container/network/volume cleanup PASS. The prior disposable
cleanup refusal was independently reconciled before this new fixture.
No installed source, live custody, provider material or VM touched. These
results establish process readiness but not actual owner database TLS
readback, native OpenBao signing, or the five-second key delivery timing.
The next source checkpoint adds fixed prewarmed v4 measurement observer,
decision reviewer, admission and transition role transports and a separate
publication writer/readback role pair. The exact current owner projection,
signed paired observation and registry proofs are canonically decoded. The
decision reviewer accepts only two measurement currentness challenges,
one fixed authorization for each distinct purpose and three fresh current
checks per purpose. Each check is tied to its own protected owner readback,
the immutable context, purpose and nonce. The observer and reviewer have
no custody or database key or network; each native decision signer sees only
its own protected purpose identity. The role supervisor binds these to the
same already-prepared owner group and original authenticated freshness bound;
prewarm never changes 60/90-second authority or the five-second start window.
No arbitrary signing statement or cold fallback is admitted.

The create-only public writer uses the existing appointed reviewer session
after exact committed consumption and before start. One publication
authorization and three nonce-bound committed owner readback proofs are
required. The root writer sees one fixed writable attempts parent,
DAC_OVERRIDE only, no DB, signer or provider credential; the separate
nonroot readback role sees that parent readonly and derives only the exact
nonce directory. It checks root-owned no-symlink directories and exact
three bounded immutable files, independently decodes the authority and
re-reads it. The host group will report publication only after independent
readback; uncertainty is reconciliation, never another write.
Actual Docker qualification detected the root-writer-only normalized
CAP_DAC_OVERRIDE and omitted default false ReadOnly field; the narrow
qualifier now permits those two equivalent representations only for the
specific writer target. An earlier CREATED-only fixture was independently
reconciled without starting it.

Actual isolated native fixture: eight production role entrypoints reached
RUNNING readiness (four owner/key roles and four decision roles); separate
root writer/readonly reader two exact CREATED daemon rows and no start.
The final stress fixture overlapped broad tests: respective group prewarm
20.813/38.004 seconds; earlier isolated eight-role prewarm 11.012/16.213
seconds. Synthetic reviewer scope proof verified and all exact temporary
container/network/volume cleanup PASS. No DB/OpenBao network endpoint or
signing in the native readiness fixture. Source integration uses real
disposable PostgreSQL current-owner reads, synthetic Transit keys, and
actual isolated root filesystem publication/readback with replay and fault
tests. Actual native DB TLS, purpose-scoped OpenBao signing, root writer
running/readback and realistic complete-chain timing remain unqualified.
The next source checkpoint connects these explicit roles through a concrete
prepared supervisor with one canonical ledger, gate, registry epoch and
publication lifecycle. A real disposable PostgreSQL test with worker-frame
transport commits a verified partial result after independent worker removal;
a failed publication readback prevents worker opening. Worker-specific
material proof uses independently mounted public broker and issuer pins,
a fresh reviewer challenge and committed owner readback for each request.
The lifecycle observer independently verifies exact CREATED/RUNNING/removed
readbacks and worker offer; observer and provenance roles share neither DB
nor broker private material. The registry epoch is fixed before capture and
never silently refreshed. Independent measurement replays the ordered capture,
and reads only the two pinned public release files. The initial expanded
native Docker readiness fixture refused a rewritten daemon bind for the
measurement release directory; that never-started synthetic role and its
fixture resources were independently reconciled. Exact individual public
file mounts replace the directory bind without weakening mount inspection.
The second native readiness fixture still refused measurement initial
inspection; both opaque file-bind aliases were independently reconciled.
The following source checkpoint replaces those binds with a domain-separated,
attempt-owned public volume, reusing the existing create-only writer and
independent readonly readback for just two release files. The measurement and
provenance command each binds the exact combined byte digest and subpaths;
the role independently verifies root ownership, mode, readonly mount and
current bytes. The registry owns the shared release volume through retirement
of measurement consumers. Its separate public verifier volume accepts only
the existing hash-pinned gh and cosign binaries at their exact measured
lengths, then independently reads back the root-owned executable files
before any registry role is created. No unchecked path alias, tool source,
credential, Docker socket or arbitrary executable is passed to the role.
A first corrected native fixture reached eight owner/decision roles and the
lifecycle observer; provenance refused another rewritten tools directory bind.
Its known created-only residual was independently reconciled. The pinned
public volume resolves both independent bind errors without relaxing
container inspection; the initial bounded binary copy refused correctly
because the already pinned cosign is 141,178,082 bytes, not under 128 MiB.
The exact length check replaced the erroneous generic cap.

Broad exact shared disposable PostgreSQL/UX/auth regression suite: 788
passed, no skips, database/network cleanup passed. All twelve changed
Python source/fixture paths passed Ruff and formatting; isolated targeted
mount/identity regressions passed 49, with one PG-only observation test
skipped in that targeted run and covered in the broad run.

Actual isolated native fixture with the final public volumes: nine production
role entrypoints reached RUNNING readiness (four owner/key, four decision,
one lifecycle observer), and three others were independently inspected
CREATED (root writer, readonly reader, provenance), not started. Under
concurrent QA load owner/decision/observer prewarm took 38.994/14.569/11.709
seconds respectively. Public tools were prepared before that prewarm.
All exact temporary roles, public volumes, networks and private fixture
volumes were retired; no native signing or provider contact. A separate
actual native TLS PostgreSQL fixture with a nonsuperuser synthetic runtime
account, the exact readonly accepted Operations source and full server name/
CA verification proved the protected owner/reviewer missing-request read
(3.417 seconds), real advisory lock, actual audit SELECT and ROLLBACK; zero
audit rows, no mutation, complete fixture cleanup. Existing positive
disposable PG owner tests use synthetic upstream target witnesses; positive
positive native TLS projection is qualified in a separate disposable
fixture described below, with explicitly synthetic upstream inventory only.
An additional isolated native writer/readback fixture ran both publication entrypoints to READY in
10.099 seconds using only a test-only substitution of the uniquely generated
volume name for the production constant, with the real mountinfo, uid,
capability, readonly and public pin checks. Both exact roles finished and
were retired, the attempts directory remained empty, and all fixture
volumes were removed. Native committed authority publication and independent actual reread were
then qualified on the same disposable native TLS fixture shape. The actual
source reader verifies the accepted Operations source. A test-only
upstream inventory witness supplies three bounded synthetic target members;
the native owner/reviewer use actual PostgreSQL request and ACK rows, actual
scope proof, two exact locked current projection reads, and one inert
consume marker/job. The isolated native root writer publishes exactly three
root-owned public bytes, the independent readonly role reopens and verifies
them, and the attempt remains inside its original bounded authority.
Neither a worker, SSH host nor material broker is opened.

Real PostgreSQL checker authorization exposed a product defect previously
masked by synthetic permission witnesses: SQLAlchemy's unqualified FOR
UPDATE on User joined the nullable role and PostgreSQL rejected it
(FeatureNotSupported). The correction locks all five required explicit
checker permission memberships in the existing transaction, and limits the
subsequent mapped User read lock to User only. The dedicated disposable
PostgreSQL test failed before this correction and passed after it,
including a concurrent non-admin membership revocation blocked until the
transaction releases the lock and a subsequent revoked checker denied.
The exact broad shared disposable PostgreSQL, UI and authentication
regressions passed 789 with no skips and DB cleanup passed; all eight
source/fixture Python deltas passed Ruff and formatting. There is no
new approval or authorization bypass.

The isolated in-memory OpenBao 2.7.3 fixture uses a new CA, real cluster ID,
actual create-only purpose provisioning, nonexportable native Transit
keys and separate JWT workload identities. It never exports a purpose
private key. In a successful actual native decision transport run the
fixture provides only synthetic paired observer/provenance evidence in
place of actual daemon/registry capture; native observer, reviewer and
purpose signer transports use the real bounded currentness protocol.
Provider audit verifies exactly two purpose signatures, admission and
transition. With the corrected actual maker/checker RBAC lock, positive
native projection took 1.532s, real native purpose decisions 21.773s,
native consume/readback 1.417s and actual writer/independent reread 5.616s;
one inert queued job and three expected audit records exist, no worker
dispatch or material access. All exact temporary roles, provider, DB,
volumes and network retired. The fixture no longer substitutes maker/
checker permission eligibility; wrong maker and self-acknowledgement
are rejected. Worker-native gate, result-key/start, credential transition/
broker/facts and the complete canonical Full Preflight remain unqualified;
no live registration.

A separate no-login public registry fixture proved the intended simpler
provenance workflow on both immutable worker and selected EE artifacts.
The pinned gh CLI's OCI attestation download mode refuses without login,
but the public registry's anonymous bearer read succeeds. The standard
referrers API returns 404 and the OCI digest-tag fallback index exists;
each attestation manifest/subject and bundle layer digest/length is checked
before parsing. Two exact untrusted bundles (SLSA provenance and SPDX SBOM)
were discovered for each release; the unrelated cosign signature bundle is
not used as a provenance/SBOM substitute. Both exact release's signatures,
provenance and SBOM independently passed the existing pinned gh/cosign
verification in a disposable read-only container with no user token,
home/config, socket or credential; trusted-root retrieval is anonymous.
The temporary public tool copy and containers were retired. Integrate this
bounded anonymous collector into the fixed native provenance role so
ordinary KAORI users never need manual gh login or CLI to request preflight.
This fixture verifies public evidence, not an actual current installed
worker observation, runtime admission or live remote result.
No user-facing Run may be enabled from these partial contracts.
DNS stays explicitly Unknown until the exact effective provider dependency/
mirror policy is independently selected and bound; no arbitrary public DNS
query. No live X300 attempt, Full Preflight, Plan admission, or Apply is
established. The ordinary operator should never have to launch these private
role commands or switch sessions repeatedly; integrate them behind the single
canonical KAORI UI operation only once their whole chain is qualified.

### Native v4 anonymous public registry discovery (isolated qualification)

The fixed provenance role now receives only the canonical collection
command, not operator-supplied bundle files or credentials. It obtains an
anonymous pull token for the fixed public KAORI GHCR package, binds immutable
manifest and blob descriptors to exact bytes and the pinned subject, and
requires one SLSA and one SPDX bundle per artifact. Only a referrers 404
permits the digest-tag OCI fallback; authentication, throttling and other
failures refuse. Registry discovery is untrusted and the existing independent
pinned Cosign and Sigstore verifier still verifies the manifest/config,
signature, provenance and SBOM before issuing a single short-lived proof pair.
The 60-second measurement freshness and original 90-second attempt are
unchanged; expensive public discovery and verification precede measurement.

Disposable native registry role: both exact public worker and selected EE
verified with no GitHub user login, credential mount, or provider contact;
ready in 37.906 seconds, one signed proof each, replay refused, exact role and
fixture cleanup passed. Twelve discovery regression cases passed after a
red-first run; broad disposable PostgreSQL and auth regression: 801 passed,
zero skips, cleanup passed. This does not yet qualify actual paired deployment
observation, worker startup, the v4 material handoff, remote facts, Full
Preflight, Plan, or installed X300 readiness. No merge, deploy or Apply.

### Native v4 closed worker and image identity qualification

Disposable TLS PostgreSQL/OpenBao, actual closed nftables gate, pinned
selected EE and independently appointed lifecycle observer qualified the
local worker offer and signed removal. Three changed diagnostic cases before
the correction consistently refused the result-key reviewer, not the gate
or public authority. All native fixture role, provider, network and volume
cleanup passed; no material stage, SSH or remote execution was reached.
In the detailed trace, exact mounted authority decoded successfully but
key-context qualification refused before checking the offer signature.
The immutable selected EE Docker ID returned by the containerd store is
the pinned manifest digest, whereas the key qualifier expected only the
pinned config digest. The independent launch observer already permits
exactly those two immutable identities and binds the exact observed identity
to the signature. The key qualifier now uses the same exact pair. No third
digest, arbitrary image, signature bypass or deadline change is permitted.

A PostgreSQL red-first regression independently signed observations with
the accepted manifest, accepted config and unrelated digest. The old
qualifier refused the manifest and correctly rejected the unrelated digest.
The corrected exact key-owner, transport, launch and prepared-launch
PostgreSQL regression passed 85 tests with zero skips and exact fixture
cleanup. Actual native post-fix timing remains to be qualified; this is not
a claim of complete worker
start, material collection, Full Preflight or Plan. The currently measured
parent offer age is about two seconds, followed by a 0.6–0.8-second protected
owner read and a 1.1-second reviewer exchange. Five fresh owner readbacks
must still fit the original start protocol. Preserve five-second start
freshness, 60-second measurement freshness and 90-second once-only attempt.
No retry against the installed X300 environment, no merge, deploy or Apply.

### Native v4 bounded parent start qualification and recovery posture

The post-fix native diagnostic accepted the exact selected EE identity and
the reviewer, but reached the original start deadline at 5.030 seconds
before all mandatory fresh owner reads completed. The protected host had
32 separate daemon commands in one running-closed capture. Two exact
paired rounds now read the same provider, gate, worker and kernel rules:
first identities then kernel, second kernel then identities. The existing
independent observer still verifies the exact signed capture. The fixed
protected owner role qualifies its already-existing canonical local Docker
socket against the CLI at startup, then obtains each exact four-role
snapshot via bounded GET-only list-by-nonce and full-ID inspect. The socket
identity and every role predicate are checked anew; no cached currentness,
additional socket in a worker, credential, fallback, or mutation endpoint.
Clock, scope, independent owner/reviewer proof count and all original
authority deadlines are unchanged.

Disposable native timing: offer age fell from 2.107 seconds to 0.690,
result-key custody completed at age 3.468 seconds, start commit and
independent readback passed, exact removal passed. A second qualification
used the real combined parent and actual native ports through worker
start. The fixture deliberately refuses only the following credential
replacement boundary, never opens material, and verifies local removal.
Result-key custody at 3.684 seconds; protected start commit at 4.864
seconds (within the unchanged five-second window), readback/worker
confirmation at 5.529 seconds. Provider audit independently verified
exactly two admission/transition signatures and one runtime-measurement
result-key signature. One started disposable job, no material use,
signed worker removal, and exact closure of all fixture roles, provider,
PostgreSQL, network and volumes passed.

The completed broad isolated PostgreSQL, combined, legacy launch, UI and
authentication regression passed 822 tests, zero skips, with fixture cleanup.
All fifteen changed source/fixture/test paths passed Ruff.

The parent timing margin is still narrow (0.136 seconds to the start
commit deadline); installed X300 deployment locks, source/workspace/Debug
currentness and cold resource contention are not represented by the
synthetic fixture binding. This is not evidence of live readiness. Keep
native credential replacement, broker, facts and final result qualification
separate and require production-shaped headroom before a live retry.
Do not silently relax the 5/60/90-second boundaries.

The projected UI now distinguishes Cancellation Pending and Attempt Window
Expired from active collection. Expiry never proves local or remote
cleanup; the concise next action explicitly requests reconciliation before
a further attempt rather than reusing historical success or suggesting an
unnecessary login. No manual CLI, new actor permission, approval prompt,
or rerun is added. Full Preflight and Plan remain unverified.

### Native v4 closed replacement and material-marker qualification

A separate disposable native parent qualification seeded only synthetic
upstream target, permission prerequisites, public issuer receipt and native
credential selector. The actual appointed reviewer and protected TLS
PostgreSQL owner performed the exact six-revision transaction (three revoked,
three active), committed its audit marker, then committed and independently
read the one-use material marker and signed public plan. The issuer reading
and material plan parsing used the original fixed read-only authority
directory, with no raw key, provider credential, or host access. The
kernel gate remained closed; the fixture deliberately stopped at collection,
verified independent signed local removal and retired all disposable
roles, provider, DB, network and volumes.

Observed result-key custody at 3.638 seconds, start commit at 4.769 seconds
within the unchanged five-second window, and independently confirmed
start readback at 5.460 seconds. Native audit verified two purpose
signatures and one result-key custody signature. Actual transaction,
readback and cleanup are qualified; actual upstream issuer/credential
selection, broker material access, remote host observations, Full Preflight
and Plan remain unverified. The source change further parallelizes the four
independent full-ID GET inspections within each fresh exact snapshot (red
sequential barrier, green eleven readback tests) without dropping checks
or caching authority. Broad disposable PostgreSQL, auth/UI and legacy
regression: 823 passed, zero skips, cleanup passed. Native timing after
this additional readback optimization still needs a production-shaped
qualification. No installed X300 changes, merge, deploy or Apply.

### Native v4 complete isolated partial-result chain

The next explicitly disposable native fixture used a newly initialized
in-memory TLS OpenBao provider, synthetic exact KV version and initial-only
broker identity, generated three SSH hosts on the same private internal
fixture network, actual pinned selected EE, and accepted Operations source
2acdce2bafd68ea8a63e806fa21909251a412aa8. Only public fixture metadata and
independently signed public issuer receipt crossed the owner/worker
boundary. The synthetic private SSH key remained inside the disposable
provider and isolated result worker; the kernel gate permitted only that
provider and the three generated host addresses/ports. No host from the
installed environment was used.

The actual native parent/worker completed the original once-only attempt:
projection 0.594 s, purpose signing 12.300 s, result-key custody at offer
age 3.098 s, protected start commit 3.997 s (1.003 s nominal margin against
the unchanged five-second check), independent start readback and worker
confirmation 4.409 s. Actual six-revision replacement, material marker
and independently reconstructed plan verified before material acquisition.
Actual native broker and combined passive read-only Runner collection
succeeded; the parent recorded `partial_recorded / complete`, independently
signed local removal, and committed a redacted PostgreSQL result with
three observed hosts. Native audit verified the exact two admission/
transition signatures, one result-key Transit signature, and exactly
one native KV data read. All generated SSH hosts, roles, gate, provider,
PostgreSQL, network and volumes were retired and no fixture container
remained. The earlier host-side fixture import error was corrected by
keeping its disposable SSH lifecycle helper standard-library-only.

This is a successful same-attempt native **partial** result on synthetic
isolated hosts, not X300/live readiness, independent Full Preflight or
a generated Plan. The target, credential predecessor eligibility and public
issuer enrollment are explicitly synthetic. Actual source/workspace/Debug
binding currentness is not measured by the fixture's no-op binding port;
the 1.003 s nominal margin requires additional production-shaped delay
qualification. Actual independent DNS, clock-reference, network-path and
privilege witnesses and canonical full-result admission remain required.
No installed grants, credential, issuer, trust, source, worker or execution
authority changed; no merge, deploy or Apply.

### Qualification limit: deployment-binding latency and Plan separation

An additional native disposable start stress run modeled 25 ms of uncached
deployment-binding latency per check, with an exact immutable release-file
rehash. The run performed 420 checks across the complete native transaction;
the two purpose signatures and one result-key Transit signature verified,
but the result-key custody age reached 4.417 s and the parent refused at
`worker-start`. Independent signed local removal and fixture cleanup passed.
This is not a measurement of the installed deployment binding, nor a reason
to extend the five-second challenge, 60-second freshness or 90-second
attempt authority. It is evidence that the nominal 1.003 s margin is not
sufficient for the production-shaped path. No live retry is warranted.

The technical result is intentionally a distinct operation and result type.
The existing review-only Plan admission reads only the newest canonical
`automation_kubespray_host_preflight` result with exact
`automation_kubespray_host_preflight_v1` kind and independently verified
current inventory, host access, source/EE and parser-receipt bindings.
A combined partial result, even containing three observed and qualified
hosts, cannot substitute for that record; targeted regression tests cover
operation mismatch, result type mismatch, and the combined partial summary.
The UI must continue to distinguish recorded observations from Full
Preflight and Plan readiness, preserving the next eligible action and
withholding execution authority.

The strengthened independent stress diagnostic repeated only the disposable
fixture with a new durable-state assertion. With 422 checks at the same
25 ms model, projection 0.794 s, purpose signing 17.224 s and result-key
custody age 4.231 s, the parent again refused at `worker-start`. The new
assertions passed: independent signed local removal, no replacement or
material-use audit row, one unfinished canonical job with no result,
exact native signature counters, and disposal of the fixture. Diagnostic
exit 0 represents verified containment, not successful worker start or
Preflight. The existing five-second start boundary was not modified.
Targeted Plan boundary tests: 57 passed, Ruff check and format passed.

### Measured critical path and next qualification decision

A phase-profiled disposable native stress run reproduced the bounded
refusal without starting material access. At 25 ms additional latency per
uncached binding check (422 checks across the whole transaction), the
offer age was 0.811 s before key delivery. Five independently authenticated
owner readbacks took 0.472, 0.464, 0.500, 0.574 and 0.582 s (2.592 s total).
Six explicit supervisor currentness calls totaled 0.384 s, reviewer
exchanges totaled 0.112 s, and custody reads totaled 0.244 s. The result
key was available at age 4.243 s. Start processing took 1.302 s and refused
with offer age 6.139 s. Signed removal, no material-use/replacement audit
rows or result, native signature counts and disposable cleanup verified.
The stage durations are nested where stated (supervisor reads include
their protected transport), not an additive end-to-end timing claim.

**Do not weaken or omit the five independent owner readbacks, native
pin checks, once-only start guard or the final separate readback.**
They protect the request, consent, scope, current attempt, custody, and
worker binding. The source-level parent is not yet a registered deployment
launcher; the live binding's Git/workspace/Debug and protected-record
currentness has not been qualified in this synthetic fixture.

The next architecture decision, if equivalence-preserving transport
optimizations cannot provide robust headroom, is to separate bounded
result-key receipt preparation from a newly issued five-second proof of
the same live worker's key possession after custody. This would be a
separate reviewed protocol design, not a timeout increase or a change
authorized by this partial result. The receiver must bind the fresh proof
to the exact receipt, previous offer, reservation, consumed once-only
attempt, worker identity, current app/source/EE, and independent owner and
reviewer authority; refuse replay, drift, expiry, revocation, partial
commit, missing proof and unknown cleanup. Receipt issuance alone would
remain incapable of material access, execution or mutation. All existing
60-second measurement freshness and 90-second attempt limits must remain
unaltered. No implementation or live authorization is implied.

A separate equivalence-preserving currentness scheduling correction
overlaps the exact workspace label-membership and immutable container-image
reads within the existing independent binding checks. The initial pin,
fresh Git/Debug/network/protected-record reads, all comparisons, and final
workspace membership recheck are unchanged. No read is cached or removed.
The new barrier test first reproduced the serialized inspection, then
passed together with image mismatch and final workspace replacement
refusal (six shared-binding tests passed). This is source-only scheduling
qualification; it does not prove the installed binding's response time or
resolve the worker-start deadline under the simulated stress.

The partial evidence modal uses the shared Violet operational callout:
a count of remaining checks, plain-language final-result and remote-operation
closure labels, and explicit Plan Eligibility rather than suggesting that
the user manually performs internal evidence checks. The latest attempt's
pending, cancellation, expiry and incomplete states keep their distinct
next-step messages; no new retry, CLI, sign-in, or execution control.
The rendering regression first failed the missing count treatment, then
the combined PostgreSQL/UI/auth/Plan regression passed 880 tests, zero
skips, before the separate shared-binding scheduling correction.

A static, credential-free browser smoke rendered the actual candidate Jinja
record modal and shared callout using the archived Violet stylesheet, not
the canonical rebuilt frontend or installed application. An isolated
headless browser profile verified both light/dark at 1280 x 800 and
390 x 844: zero document/card horizontal overflow, 3 desktop and 1 mobile
metric columns, 7 pending checks, correct theme background/text, focus
contained with Tab and Escape closing the native modal. The four synthetic
screenshots were inspected; the isolated browser and its temporary profile
were retired. This is layout smoke evidence, not actual icon/runtime
interaction, canonical CSS rebuild or installed human UAT.

Final exact isolated candidate regression, after all source/UI scheduling
changes: 886 passed, zero skipped, 305.78 seconds; Ruff check and format
passed, changed-file whitespace passed, and disposable PostgreSQL/network
cleanup passed. These counts are one final test run, not a sum of prior
overlapping runs. No full live start, independent native witness chain,
canonical Full Preflight, Plan, deploy, Apply or official admission is
established by this result.

The isolated Docker CLI microbenchmark used one generated labelled
workspace container, its exact immutable image and final membership read
in both alternatives, with 20 alternating samples per alternative. Median
subphase time was 108.23 ms sequential and 80.90 ms overlapped; sample p95
147.91 ms and 119.12 ms, respectively. All three exact equality reads
passed and the generated container was removed. This is approximately
25% median improvement of that subphase only, not an installed binding
or complete start-path benchmark; no readiness claim is advanced.


### Independent native witness and effective DNS handoff (candidate)

The combined passive collector remains source-pinned, unprivileged and
read-only. Its effective UID does not prove prospective Kubespray privilege;
local route/interface/port facts do not prove network policy; resolver
configuration does not prove DNS resolution; local time does not establish
independent clock skew. The new consumer can correlate independently
qualified evidence without granting an additional action, source admission,
credential permission, remote cessation, Full Preflight, Plan or Run.

The deployment owner must separately admit the following immutable read-only
public inputs before qualifying an actual native attempt. These mounts are
candidate contracts, not installed components or instructions to create them
manually on a running environment.

| Owner | Fixed protected input | Exact qualification |
| --- | --- | --- |
| Provider DNS policy owner | `/run/kaori/combined-provider-dns-policy`: `policy-root.pub`, `connection-<id>-pin`, `connection-<id>-policy.json` | A separately authenticated provider-policy digest and signed policy root bind the exact canonical context without DNS, connection, approved provider policy reference, complete required names/expected addresses per host, and a validity window bounded by the source/access scope. Unappointed caller DNS requirements are refused. The verified digest enters the canonical target fingerprint; a later changed or expired policy denies currentness. |
| Independent witness appointment owner | `/run/kaori/combined-independent-witness-authority`: `root.pub`, `attempt-<nonce>.json`, `attempt-<nonce>.appointment` | Exact attempt binding/result fingerprint, independently pinned signed appointment, four distinct role keys and purpose references, and exact bounded bundle size/digest. Root/pins remain external to the worker and evidence producer; existing result/reviewer/measurement/admission/transition keys must not be reused. |
| Independent observation producer | `/run/kaori/combined-independent-witness-evidence`: `attempt-<nonce>-part-00.bin` through the exact manifest-bound final part | Immutable public, signed evidence only, maximum 16 × 16 KiB parts; no provided key choice, path, credential or action. Exact context/result/attempt match; all part bytes, digest and appointment are requalified before canonical commit and terminal readback. |

The trusted roots are exact 32-byte Ed25519 public keys; the DNS pin is
the exact lowercase 64-byte ASCII SHA-256 of the canonical signed policy.
The two witness mounts must be independently authenticated and read-only,
not caller-controlled files. All evidence selection uses the exact current
connection or attempt; absence of an entire admission is explicit Unknown,
whereas partial files, an unqualified mount, stale/malformed policy,
mismatched digest or disappearing readback fail closed. No older success
replaces an incomplete combined attempt.

The future native producers must still be admitted and independently
qualified on their own merits: (1) the provider's actual effective DNS
policy and bounded resolution from each required host, (2) independently
observed exact prospective API/kubelet/Calico path policy, not broad scans
or temporary listeners, (3) a current native scoped privilege-eligibility
policy without performing privilege escalation, and (4) a synchronized
independent reference clock and actual per-host bounded observation
interval. Local-only worker claims, copied test fixture proofs or an
approval entered in KAORI are not evidence of those native outcomes.
The protected appointment owner and the separate purpose-specific
producers/transport require their own exact source/EE, custody, attestation,
currentness, lifecycle, and failure/cleanup qualification.

The optional private native coordinator candidate now binds four provider
receipt sources at `/run/kaori/combined-native-provider-observation/<purpose>`.
Each exact project volume subpath is independently mounted read-only, with
a canonical `attempt-<nonce>.json` and at most two bounded immutable parts.
A correct installed mount with no exact attempt files is Unknown; an absent
or mismatched mount after native installation, orphaned receipt, digest or
purpose mismatch, or drift fails closed. The coordinator checks the current
installation and appointments before material collection. Only after the
signed passive result is independently verified and local worker removal
is verified does it qualify provider signatures, publish exact evidence
then authority through separate create-only owners, and require exact public
readback before canonical commit. An uncertain write requires reconciliation,
not a retry. The passive worker gains no provider, writer, policy or signer
mounts. This composition is optional and not registered by the candidate;
no live provider receipt is claimed by synthetic qualification.

**Full Preflight access-batch candidate:** on the disabled Development
connection, the owner can prepare the exact three-host selection in a
single KAORI modal. One transaction records three local credential drafts
and three technical v4 remote credential drafts, with the existing
mandatory audit event per record. An overlapping active or draft record,
a stale host/reference guard, a missing member, or an audit failure holds
the batch; no partial cohort is committed. Existing facts-only records
and committed facts evidence are retained.

The managed credential-evidence intake accepts one homogeneous remote
operation per six-member cohort: the existing facts-only remote operation
or the exact technical v4 remote operation, never both. Every member
still passes its original exact-target qualification. The typed signature
proves the provider identity/version only; its cohort and independent
local approval are requalified separately. The technical reader does not
treat an earlier facts-only grant as technical permission. Native setup,
protected independent DNS/network/privilege/clock observations, technical
review and attempt-scoped authority remain separate; requesting the batch,
preparing credential evidence or seeing a ready status is not execution
admission.

**Technical custody preparation candidate:** the private Development installer
can prepare all six distinct nonexportable Transit purpose keys and JWT
workload enrollments in one separately approved, existing native recovery
boundary. Before the first mutation it qualifies the exact project, cluster,
source, image and six distinct public workload identities. It publishes only
the protected historical public pin handoff after native authority retirement.
Each purpose is reauthenticated in an isolated read-only child mounting exactly
one workload identity; native key readback, cross-purpose denial, exact
source ancestry, prior four role identities, and unchanged receipt bytes are
verified. A completed exact handoff can be requalified without a new recovery;
partial or mismatched custody is held for reconciliation. This step does not
install independent observer appointments, provider registrations, evidence
mounts or sign an installation receipt. It does not authorize host access,
Full Preflight, Plan, or execution. A separate installed-product adapter has
to qualify the same independent boundaries; routine end users never create
these keys or paste any tokens.

**Operator identity and inventory history:** the public SSH Import Review
binds same-account identity confirmation to the selected pending event,
current local independent Super Admin, exact requester/reviewer roles,
bundled cluster/source, public Ed25519 fingerprint and expiry. A stale
valid form returns to its own review without recording approval. An
explicit fresh approval still records only the public review; it does not
import a credential, grant SSH access or contact the provider. On the
Plans prerequisite card, identity confirmation binds selected local
connection, source/inventory registry and eligible check/evidence-review
actions without resolving credential material or starting a diagnostic or
worker. The actual current action remains explicit and separately
qualified.

An exact previously reviewed inventory snapshot with matching historical
OpenBao readback and verified Ansible parser remains visibly recorded
even when the review request expires. A duplicate request for that exact
committed snapshot is refused; the Publication Status view shows the
recorded snapshot and does not requeue publication or parser verification.
A changed qualified source, host registry or CIDR snapshot still requires
a new independent review after the previous window. Historical
verification is not a new publication authority, current runtime lease,
Full Preflight or Apply permission.

**Technical Review interaction:** an eligible local maker or independent
checker confirms the current account using the existing in-context
password/MFA flow. The confirmation digest binds the current actor,
connection, source review, exactly one eligible action and original
server-derived operation guard. Password or MFA completion only returns
to the current review modal; it does not record the action. A valid
but stale explicit POST is checked against the current scope and guard,
then returns without a write. Changed, expired, wrong actor or mismatched
requests cannot silently record decisions. The Work Inbox pending request
link only selects a view; it is not identity proof or action authority.

The latest committed partial is historical evidence. Mere expiry of its
user review window does not reopen an unchanged request or cause another
attempt. The exact prior request, job binding, qualified committed
partial projection and latest recorded job must agree; an incomplete or
mismatched result requires reconciliation rather than fallback to older
evidence. A materially changed canonical target/source scope can request
a new explicit reviewed attempt after the original window only when the
previous committed result qualifies. Future independent provider registry
or policy changes must be included in the canonical target scope before
claiming a new qualified attempt. This preserves historical observations
and does not mark Full Preflight, immutable Plan or Run as admitted.

**Protected installation package candidate:** the six isolated native
readbacks now return their public key and deterministic native purpose
reference, derived from the exact project, native cluster, JWT authority,
Transit mount/key/version and workload public-key digest. The host owner
collects the six exact results, compares their original immutable handoff,
checks the previous four custody identities remain distinct, and can
requalify an ancestral custody receipt on an exact descendant source
without rotating keys. A read-only installation intent binds the current
source/image, project/cluster, selected connection, source-review
fingerprint, EE, historical custody and previous custody fingerprints,
all native pins, excluded existing roots, independently read provider
source identities and the qualified DNS policy generation. The deployment
owner must independently approve that exact intent digest, not a free-form
statement. The two signed statements (installation and registry) are
qualified against the same intent and current independent readbacks.
Approval, identity, source, policy or expiry drift refuses before any
next signature; uncertain outcomes are not retried. Missing providers
remain explicitly unavailable with no provider writer role, no fabricated
key and no passive-worker mount. Historical custody is not a new
appointment or execution permit.

The signed public transport contains only the exact installation and
registry plus the approved intent fingerprint. Its independent expected
digest is retained by the deployment owner. The installer-only package
writer uses a generation-specific private subpath, one create-only
root-owned public file and exact readback; the independent reader uses the
same subpath on a read-only mount and requalifies both signatures, the
approved intent and current source/custody/policy. Neither has a signing
key, and the passive worker has no package mount. A partial generation,
changed bytes, writable/missing reader mount or unexpected nested mount
is refused; an already complete exact generation can be read without
another signing step. These are source-only contracts exercised with
synthetic public artifacts and actual disposable Docker mounts; no live
owner signing port, service, mounting, provider registration or
controller activation is authorized by them.

**Remaining installation boundary:** actual native provider observation
adapters must source DNS resolution from the effective provider policy,
prospective exact network policy from the provider control plane, scoped
privilege eligibility from authoritative access policy, and independent
clock intervals from a separately synchronized reference. The deployment
owner must bind the four provider public pins and six native custody pins
to one independently authenticated installation receipt, install protected
role mounts and verify writer/reader continuity. No source adapter may
substitute the passive collector's facts or an approval for independent
provider evidence; a missing real source remains Unknown and never
authorizes Full Preflight, Plan or Run.

**Installer source-identity prequalification candidate:** an independently
authenticated deployment-owner expectation and separately read native provider
pin are prerequisites, not values selected in the application. A registered
source adapter supplies a narrow signed public identity receipt binding its
purpose, exact installation scope and implementation fingerprint to that
already admitted provider pin. The installer-only read port verifies the
receipt and current owner/pin readbacks on an exact generation-scoped
read-only mount before passing it to the existing installation intent.
Confirmed absence requires explicit owner enumeration, no native pin and an
empty qualified mount; missing or unqualified metadata refuses. This uses the
existing provider key, not an additional operator signing ceremony. The
source-only reader and disposable mount fixture do not install a provider,
issue a key, grant access, start collection or authorize any execution.

The protected installer preparation supervisor binds the already verified
portable checkout and exact private project custody state to this read
port. It reads the existing six-purpose custody before contacting the
deployment-owner/source metadata ports. Missing custody returns an explicit
setup requirement without reading provider pins or policy; partial,
unreadable or changed custody refuses. Qualified custody and current owner
exclusions feed the canonical read-only intent. Neither a generic UI
callback nor a caller-selected path may replace the custody or provider
readers. Preparation is not approval, enrollment, publication or execution
authorization. A separately admitted installation owner must still supply
the authentic scope, checkout, source expectations and native pin ports.

The installer review projection distinguishes missing custody, missing
independent sources, an exact intent awaiting owner approval, and
unqualified setup. A qualified-source count is not a registered-source
count. Its presentation exposes only status, counts and purpose labels;
the exact intent fingerprint remains in the protected independent owner's
handoff. The owner approval reader must match that exact fingerprint
before and after fresh preparation; it never signs the package or
publishes status. The application's existing installed-status reader is
unchanged, and a partial approved installation never verifies Full
Preflight, Plan or Run.

The protected owner can compose the exact approved review using only
the same privately bound canonical custody, source and owner readbacks.
The existing two package signing ports requalify those readbacks before,
between and after signatures. An uncertain signature is not retried.
Independent readback derives the review again and checks the separately
retained expected public package fingerprint and both signatures, without
a sign port. This returns an immutable package candidate only; the
existing create-only delivery and actual installed status operations
remain separate admission steps. The source-only fixture uses synthetic
signatures and never establishes live native authority.

#### Native provider session and immutable receipt protocol

The independent provider group is private installer composition. For each
configured purpose the deployment owner supplies an exact current
registration (installation fingerprint, provider pin, purpose, and native
source implementation fingerprint). Before passive collection, that provider
must return its own signed start receipt for the exact appointment, target
context, source identity, opaque native capture reference and bounded
window. A registered provider has no silent fallback. On signed-result
delivery the final source receipt embeds the exact signed start and
appointment fingerprint. The owner requalifies both signatures, source,
result, target context and all typed observations before publishing public
parts followed by the manifest on the single-purpose writer mount.
No capture may publish until every attempted native capture has independently
confirmed signed closure. A lost start/finalization/close/publication
response requires exact readback and, where uncertain, reconciliation; no
repeat close, overwrite, or automatic retry. A purpose without an admitted
adapter remains Unknown, and an unexpected receipt for it is refused.
The parent aborts native captures on every post-appointment failure,
including failed passive collection or uncertain local removal. This adds
no host credential, worker mount, execution admission or new sign authority.

Actual implementation applicability in the current candidate:

| Purpose | Required independently authenticated source adapter | Not sufficient |
| --- | --- | --- |
| DNS resolution | Effective provider DNS policy and bounded resolution from each required host, exact names and answers bound to the policy generation | Local resolver configuration or an unverified lookup from the controller |
| Prospective network policy | Native provider control-plane policy for exact API, kubelet and Calico role/protocol paths, with authoritative source revision and effective policy readback | Topology intent, socket state, a broad port scan or opening temporary listeners |
| Privilege eligibility | Authoritative native access-policy metadata for the exact future Kubespray identity/scope, without exercising privilege | Passive UID, OpenBao credential metadata or executing sudo |
| Independent clock | Separately synchronized reference authority and per-host before/after observations covering the actual passive attempt | The worker's own clock timestamp or an assumed fixed offset |

The current Application integrations supply Ansible, GitHub and OpenBao
contracts, not a separately authenticated DNS, prospective network-policy,
native privilege-policy or reference-time provider. The existing passive
Ansible technical facts and OpenBao custody are not substitutes. The
transport and writer source are therefore qualified with synthetic
provider identities and disposable mounts only, not registered for X300.
The next installation decision must name the real available source
authority for each desired purpose (or explicitly retain Unknown), its
read-only workload identity, expected source implementation fingerprint,
public registration receipt and exact project-private mount composition.
An installer may automate that admitted setup; it must not infer provider
authority from a user's app login, an existing SSH material grant, or this
source test fixture.

#### Deployment-owned registration and topology gate

The native installation requires six distinct non-exportable appointment,
DNS-policy and witness custody pins. Provider source pins are optional only
when the admitted native metadata confirms the corresponding source is
absent; no placeholder key is created for an unavailable provider. The
separate deployment-root signed registration manifest identifies the exact
installation fingerprint and scope, with all four purposes explicitly
registered or unavailable. A registered entry includes its provider key,
authority reference and source implementation fingerprint; the installer
independently reads authenticated actual source metadata twice. An
unavailable entry requires confirmed absence, never a transport failure
interpreted as absence. The deployment owner requalifies the signed manifest
and native metadata on every protected read. A changed, expired or foreign
manifest, an absent pin with receipt files, or disappearing registered source
refuses instead of degrading to Unknown mid-attempt.

The source candidate derives the exact protected public role topology from
that signed registration. Four immutable read-only source locations permit
a genuine empty readback; only registered purposes receive a single-purpose
write mount. Separate authority/evidence writers and result-owner read-only
mounts are preserved; the coordinator receives only the protected public
read-only locations. A DNS provider requires an immutable policy generation,
and the coordinator verifies it against the canonical technical context.
The passive collection worker has none of these mounts. Independent actual
role mount readback must match this topology before any appointment and
again before witness publication. This contract prepares the installer
composition but does not create any live provider workload, key, grant,
volume, credential, host access or authority.

If no independent native providers are presently available, the normal
Development read-only partial preflight can still evaluate the existing
passive facts with the four independent results Unknown. No witness
installation or provider custody should be invented simply to produce a
green status. Full Preflight, Plan execution and Kubespray Apply remain
outside this qualification. Connecting a real source later is a separate
explicit source/identity installation, not repeated operator signing.

Normal installed KAORI operation must not ask customers to sign files,
copy public roots, provision temporary tokens, switch sessions or execute
routine CLI steps. The deployment/installer owns the initial protected
identity and purpose-key appointment, and the native controller performs
subsequent bounded evidence collection, signing, publication, verification
and cleanup automatically after independently authenticated authorization.
The existing UI handles review request, same-account identity confirmation
and current acknowledgement, not external terminal work. A human-only
custody recovery is a separate exceptional installation/recovery boundary,
not part of each preflight. Existing maker/checker and deployment
governance remain, without repeated independent reviews of routine code
changes or re-running previously verified steps.

### Development-only partial UAT launcher

The partial UAT route is a distinct private Development operation:
`worker-combined-partial-preflight`. It accepts an exact positive connection
and the existing committed combined request fingerprint, which the protected
owner independently re-reads together with the actual maker/checker
acknowledgment. It cannot take a caller-provided source, target members,
credential, signer, generic command or legacy facts-v1 deployment receipt.
The existing native installation/clean source/portable binding checks and
network-none temporary operator are retained.

The deployment owner must first confirm the exact source/gate/controller
artifact fingerprint; its operation-specific canonical public receipt is
created once in an independently read-back root-owned disposable volume,
mounted at `/run/kaori/combined-deployment` read-only. The separately
digest-pinned public verifier directory contains exactly gh and cosign; it
does not carry the deployment receipt or any GitHub login, token or native
private credential. Combined provenance collection is anonymous within
the existing fixed isolated registry role. The public deployment volume
is removed after terminal cleanup; an uncertain write/cleanup or refused
result requires reconciliation, never an automatic retry or legacy
fallback. Only the bounded partial outcome is printed.

**Development deployment prerequisite:** the exact combined Operations v4
source has its own project/revision-bound named public volume; the historical
facts source is never reused. The portable installer option
`--stage-combined-source` runs only through the existing private local
Development lifecycle, with an exact confirmation before installation.
It clones the pinned public Operations revision without credentials, verifies
the exact clean revision and pinned blobs in a separate network-disabled
read-only container, and publishes a private projection marker only after
that readback succeeds. An already qualified source is verified, not rewritten;
unmarked or mismatched volumes are preserved and refused, never automatically
repaired. The canonical portable Compose editor configuration projects only
that exact volume into the workspace read-only with no copy. Reopen only the
workspace through the existing VS Code DevContainer workflow, retaining the
running infrastructure and existing data volumes; require the actual fixed
mount to pass readback before a new review request. No provider, custody, host
access, execution or source-admission transition is implied. This is a
deployment-operator action, not an ordinary product user workflow.

**UAT order:** confirm exact source synchronization, official VS Code
Development Debug HTTPS, worker artifact and issuer/broker/host evidence
current, then build and qualify exact deployment tooling before the
time-limited review. The existing Remote Preflight Review modal presents
the maker Request Review and independent checker Acknowledge Review
with in-context Confirm Identity if needed. The committed exact request
fingerprint is retained by protected deployment orchestration, not typed
or pasted by the customer. Obtain the actual independent review decisions,
then invoke the separately approved private partial UAT action exactly
once. Verify one redacted committed partial result, three observed hosts,
local cleanup and unchanged Full Preflight/Plan HOLD, plus Unknown for
unavailable independent provider observations. No ordinary product user
CLI, repetitive signing, new custody key, or automatic review/approval is
implied. This is not a registered production application dispatch route.
No official admission, main/release promotion, Plan or Kubespray Apply
is authorized by the Development partial run.

These are source-only contracts. Until the actual provider and producer
authorities are separately admitted, the combined result remains Partial
Evidence Recorded; final source/EE admission, canonical full-result
verification and remote-operation cessation remain HOLD. The Plan guard
does not reuse legacy host preflight after a combined attempt; no Plan
materialization or execution is authorized by this handoff.
