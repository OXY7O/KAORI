<!-- Historical source capture for #6720. Original supplied text begins after the following note. -->

> **Archival source — not normative.** Source: user-provided Library attachment `Pasted text(20261230-114520).txt`, original lines 1–1087, recovered 2026-12-31 WIB. Original review text follows verbatim as retrieved. Source's cited branch links and historical claims describe its original review, not newly verified runtime evidence. The joined B transition and pending footer are deliberately retained. See [recovery register](detailing-recovery-register.md) for qualification. Do not use this capture as authorization to implement or execute.

# **ACT16 — Verification, Compensation & Recovery**

**ACT15 disetujui: Opsi B — Safety-aware Federated Failure & Recovery Management.**

ACT16 melanjutkan pembahasan mengenai apa yang harus dilakukan KAORI setelah native execution selesai, gagal, menghasilkan partial outcome, atau kehilangan kepastian terhadap kondisi infrastructure.

Prinsip utamanya:

> Execution proves that an action was performed. Verification proves that the intended outcome was achieved.

KAORI tidak cukup hanya mengetahui bahwa Ansible Runner mengembalikan exit code `0`, Kubernetes API menerima mutation request, atau OpenBao berhasil menerbitkan credential. KAORI harus mengetahui apakah applicable operational objective benar-benar tercapai.

## **1. Architecture objectives**

| Capability           | Responsibility                                                 |
| -------------------- | -------------------------------------------------------------- |
| Verification         | Establish actual operational outcome                           |
| Reconciliation       | Resolve differences between intended and observed state        |
| Compensation         | Perform a qualified corrective action against unwanted effects |
| Rollback             | Restore a previous state when natively supported               |
| Recovery             | Restore an acceptable operational condition                    |
| Cessation assessment | Establish whether previous execution has stopped               |
| Target claim release | Prevent conflicting infrastructure operations                  |
| Remediation closure  | Close findings using sufficient current evidence               |
| Accepted Risk        | Govern explicitly accepted residual risk                       |

Kesembilan capability tersebut saling berhubungan, tetapi tidak boleh dianggap sebagai satu generic rollback mechanism.

## **2. Existing implementation — source review**

Source berikut telah diperiksa kembali langsung dari repository `OXY7O/KAORI`, branch `kaori/review/staging-uat`.

| Existing source                                                                                                                                                                       | Responsibility                                       |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| [resolver/service.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/intelligence/resolver/service.py?utm_source=chatgpt.com)                                       | Native execution result and post-action verification |
| [resolver/tasks.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/intelligence/resolver/tasks.py?utm_source=chatgpt.com)                                           | Asynchronous verification and retry                  |
| [resolver_contracts.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/common/resolver_contracts.py?utm_source=chatgpt.com)                                         | Verification, rollback plan and result contracts     |
| [verification.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/verification.py?utm_source=chatgpt.com)                       | Independent Kubernetes API readback                  |
| [verification_evidence.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/verification_evidence.py?utm_source=chatgpt.com)     | Transactional partial verification evidence          |
| [provision_apply_outcome.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/provision_apply_outcome.py?utm_source=chatgpt.com) | Qualified native Runner recap                        |
| [provision_registration.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/provision_registration.py?utm_source=chatgpt.com)   | First-cluster registration transaction candidate     |
| [run_cessation.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/run_cessation.py?utm_source=chatgpt.com)                     | Independent signed cessation assertion               |
| [run_recovery.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/run_recovery.py?utm_source=chatgpt.com)                       | Unresolved Run recovery hold                         |
| [run_reservation.py](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/app/infrastructure_automation/kubernetes/run_reservation.py?utm_source=chatgpt.com)                 | Durable target reservation and review-only release   |

Canonical architecture reference: [Domain 10 — Resolver Engine and Safe Remediation Boundary](https://github.com/OXY7O/KAORI/blob/kaori/review/staging-uat/docs/architecture/domain-10-resolver-engine-safe-remediation.md?utm_source=chatgpt.com).

### **Existing architecture authorities**

| Issue                                                                      | Status | Relevant contract                                      |
| -------------------------------------------------------------------------- | ------ | ------------------------------------------------------ |
| [#900](https://github.com/OXY7O/KAORI/issues/900?utm_source=chatgpt.com)   | Closed | Central Intelligence and domain evidence ownership     |
| [#4801](https://github.com/OXY7O/KAORI/issues/4801?utm_source=chatgpt.com) | Open   | First independently verified Kubernetes provisioning   |
| [#5500](https://github.com/OXY7O/KAORI/issues/5500?utm_source=chatgpt.com) | Open   | Signed cessation assertion, not actual cessation proof |
| [#770](https://github.com/OXY7O/KAORI/issues/770?utm_source=chatgpt.com)   | Open   | Reapply KAORI Intent versus Accept Provider State      |
| [#1511](https://github.com/OXY7O/KAORI/issues/1511?utm_source=chatgpt.com) | Open   | Fail-closed Alert Intelligence reconciliation          |
| [#995](https://github.com/OXY7O/KAORI/issues/995?utm_source=chatgpt.com)   | Open   | Future narrowly scoped automatic remediation           |

Semua issue tersebut telah dibaca kembali. Open issues merupakan applicable requirements atau planned work, bukan bukti bahwa seluruh capability sudah operational.

## **3. Important findings**

Source review mengonfirmasi beberapa boundary yang sangat penting.

| Finding                    | Existing behavior                                       |
| -------------------------- | ------------------------------------------------------- |
| Resolver verification      | Explicit adapter `verify()` contract                    |
| Rollback metadata          | Supported as plan and reference                         |
| Automatic compensation     | Not provided by Domain 10 contract                      |
| Runner recap               | Does not establish cluster verification                 |
| Kubernetes API observation | Independent read-only provider observation              |
| Partial verification       | Explicitly not final provisioning acceptance            |
| Cluster registration       | Inspected transaction remains documented as source-only |
| Recovery hold              | Does not authorize execution or target release          |
| Signed cessation claim     | Does not prove actual remote cessation                  |
| Review target release      | Restricted to eligible never-dispatched reservations    |

Existing architecture sudah mengarah pada domain-native verification dan recovery. Kita tidak perlu membangun universal rollback engine.

## **4. Architecture options**

**A — Centralized Verification & Rollback**

Execution Outcome

Generic Verification Engine

Success

Rollback

Uniform workflow, but limited understanding of provider-specific recovery semantics.

**B — Federated Verification & Governed Recovery**

Native Outcome Evidence

Independent Verification

Verified

Reconcile

Compensate

Recovery Hold

Domain-native recovery with shared evidence and governance contracts.

| Aspect                   | A                      | B                |
| ------------------------ | ---------------------- | ---------------- |
| Native semantics         | Flattened              | Preserved        |
| Infrastructure safety    | Limited                | Strong           |
| Recovery flexibility     | Generic rollback       | Capability-aware |
| Cross-domain consistency | Uniform implementation | Shared contracts |
| Auditability             | Moderate               | Strong           |
| Existing KAORI alignment | Partial                | Strong           |

**Rekomendasi: Opsi B — Federated Verification, Compensation & Governed Recovery.**

## **5. Verification architecture**

Aku merekomendasikan lima evidence layers yang membedakan native execution dari actual operational acceptance.

01

**Native Outcome**

Did the native engine complete the requested operation?

02

**Resource Identity**

Is the observed resource the exact intended target?

03

**State Conformance**

Does observed state match the approved intent?

04

**Functional Health**

Does the affected capability function as expected?

05

**Operational Acceptance**

Have all applicable acceptance requirements been satisfied?

Tidak semua operation membutuhkan lima layers dengan kedalaman yang sama. Applicable verification requirements ditentukan oleh operation contract, risk dan owning domain.

| Operation                 | Required verification example                                                  |
| ------------------------- | ------------------------------------------------------------------------------ |
| Inventory synchronization | Complete and current committed inventory                                       |
| Deployment restart        | Exact workload identity, rollout completion and readiness                      |
| Certificate renewal       | Correct certificate identity, validity, chain and applicable consumer adoption |
| Linux patching            | Installed package versions and service health                                  |
| Backup                    | Artifact integrity and applicable recoverability evidence                      |
| Kubernetes provisioning   | Independent API, expected topology and applicable functional acceptance        |
| Access remediation        | Exact effective permissions and intended grant state                           |

## **6. Existing Resolver post-action verification**

Existing `verify_resolver_execution()` sudah menggunakan separate verification contract.

Source review mengonfirmasi bahwa:

- Hanya journal dengan native status `succeeded` yang dapat memasuki normal post-action verification.
- Persisted execution result digunakan untuk membangun verification context.
- Adapter `verify()` mengembalikan status, summary dan evidence.
- Verification result disimpan ke `IntelligenceExecutionJournal.result_json`.
- Applicable AlertCase closure dipanggil ketika verification menghasilkan `verified`.
- Terminal verification outcomes menghasilkan Activity Audit.

Existing verification statuses:

**Pending**

Outcome not yet established

**Verified**

Expected outcome established

**Failed**

Verification contract not satisfied

Ketiga existing statuses tersebut dapat dipertahankan. Tidak perlu langsung membuat enum baru.

Namun, verification failure reason harus membedakan actual observed failure dari ketidaktersediaan evidence.

## **7. Verification retry**

Existing Resolver verification task memiliki konfigurasi berikut.

Maximum retries

# **12**

13 total attempts including initial attempt

Retry interval

# **10s**

Fixed countdown

Retry waiting

# **120s**

Excludes initial delay and processing

Existing task menangani pending verification dan temporary provider evidence unavailability melalui bounded retries.

Setelah budget habis, verification failure dicatat dengan reason seperti `verification_timeout` atau `verification_provider_unavailable`.

Ini sudah sesuai ACT15: **verification retry tidak mengulang mutation.**

Namun, 120 detik bukan universal verification deadline untuk seluruh KAORI operations. Kubernetes provisioning, certificate deployment dan backup recovery dapat membutuhkan operation-specific deadlines.

## **8. Verification failure versus infrastructure failure**

| Observed condition                        | Correct interpretation                |
| ----------------------------------------- | ------------------------------------- |
| Workload explicitly unhealthy             | Observed functional failure           |
| Kubernetes API unreachable                | Outcome cannot be established         |
| Evidence expired                          | Currentness not established           |
| Resource identity differs                 | Target identity conflict              |
| Expected rollout incomplete               | Verification pending, within deadline |
| Verification deadline exhausted           | Verification unsuccessful             |
| Provider reports success without readback | Native outcome only                   |

KAORI boleh menggunakan existing `failed` verification status untuk exhausted verification attempts, tetapi UI tidak boleh menyimpulkan infrastructure rusak apabila penyebabnya hanya evidence unavailable.

## **9. Independent verification**

Independent verification tidak selalu membutuhkan separate application atau worker pool baru.

Independence harus mengikuti threat model dan applicable operation contract.

| Independence dimension | Requirement                                       |
| ---------------------- | ------------------------------------------------- |
| Evidence source        | Not merely the original execution response        |
| Resource identity      | Independently established exact target            |
| Observation            | Fresh readback of actual state                    |
| Credential             | Applicable independently qualified read authority |
| Runtime                | Independently qualified when required             |
| Acceptance             | Not self-certified by untrusted execution output  |

Untuk ordinary low-risk operation, separate readback melalui provider adapter mungkin cukup.

Untuk protected Kubespray provisioning, existing independent identity, trust, runtime dan read-only credential boundaries harus tetap dipertahankan.

## **10. Kubernetes provisioning verification**

Existing `PilotReadback` menggunakan committed summary schema version 6 dengan explicit evidence boundaries.

Untuk first-cluster pilot, expected topology tetap satu control plane dan dua workers.

**Independent Kubernetes API Observer**

Qualified identity, trust and read-only access

**Control Plane**

Expected node identity

**Worker 1**

Expected node identity

**Worker 2**

Expected node identity

Applicable verification coverage

Cluster identity

Node identity and topology

API readiness

Core component readiness

DNS deployment and endpoints

Kubelet version and reported runtime

Existing verification contract coverage, not live evidence of a successfully provisioned cluster.

### **Important verification boundaries**

Source `verification.py` secara eksplisit mempertahankan beberapa flags berikut sebagai `False`.

| Evidence flag           | Value in partial readback |
| ----------------------- | ------------------------- |
| `etcd_quorum_verified`  | False                     |
| `cni_cri_verified`      | False                     |
| `provisioning_verified` | False                     |
| `mutation_authorized`   | False                     |

Artinya, existing API readback tidak boleh langsung digunakan untuk menyatakan seluruh provisioning acceptance selesai.

API etcd readiness juga tidak sama dengan direct etcd membership atau quorum verification.

Ini merupakan existing evidence integrity contract yang harus dipertahankan.

## **11. Native outcome versus provisioning acceptance**

01

**Approved Immutable Plan**

Exact source, targets and expected topology

02

**Native Apply**

Authorized Ansible Runner execution

03

**Qualified Runner Recap**

Sanitized native outcome

04

**Independent API Readback**

Exact cluster and resource identity

05

**Applicable Acceptance Evidence**

Required functional and safety checks

06

**Canonical Registration**

Existing Integration and Cluster records

Existing `provision_registration.py` masih mendokumentasikan dirinya sebagai source-only transaction candidate. Karena itu, keberadaan file tersebut tidak membuktikan bahwa end-to-end registration sudah operational.

Actual acceptance tetap mengikuti #4801 dan integrated UAT #5172.

## **12. Reconciliation architecture**

Reconciliation merupakan proses memahami dan menyelesaikan perbedaan antara approved intent dan actual observed state.

**Desired State**

Approved KAORI intent

**Observed State**

Authoritative provider evidence

**Reconciliation Assessment**

Identity · Currentness · Drift · Ownership · Safety

Already Converged

Reapply Intent

Accept Provider State

Recovery Required

Existing issue #770 sudah menetapkan dua reconciliation directions yang tepat.

| Direction             | Behavior                                                                              |
| --------------------- | ------------------------------------------------------------------------------------- |
| Reapply KAORI Intent  | Preserve approved desired state and perform governed provider reconciliation          |
| Accept Provider State | Propose observed state as new desired intent and validate through applicable approval |

Accept Provider State bukan sekadar menghapus drift warning.

Perubahan tersebut menghasilkan applicable new committed intent, provenance dan evidence. Jika provider state masih melanggar policy, finding tetap dapat muncul meskipun desired state telah diperbarui.

## **13. Reconciliation versus mutation**

| Activity                                | External mutation                                 |
| --------------------------------------- | ------------------------------------------------- |
| Refresh observed state                  | No                                                |
| Compare desired and observed state      | No                                                |
| Determine actual execution outcome      | No                                                |
| Prepare recovery assessment             | No                                                |
| Accept provider state into KAORI intent | No provider mutation; governed KAORI state change |
| Reapply desired state                   | Yes                                               |
| Execute compensation                    | Yes                                               |
| Restore backup                          | Yes                                               |

KAORI sebaiknya melakukan automatic reconciliation assessment sebanyak mungkin, tanpa otomatis mengubah external infrastructure.

## **14. Compensation versus rollback**

Keduanya perlu dibedakan secara eksplisit.

| Concept          | Meaning                                             |
| ---------------- | --------------------------------------------------- |
| Rollback         | Restore a qualified previous state                  |
| Compensation     | Apply another operation to counter unwanted effects |
| Forward recovery | Continue toward a safe and acceptable state         |
| Restore          | Recover from a qualified backup or snapshot         |
| Reconciliation   | Establish and resolve state differences             |

Contohnya:

| Operation                    | Applicable recovery                                       |
| ---------------------------- | --------------------------------------------------------- |
| Kubernetes Deployment update | Restore a qualified previous workload revision            |
| Linux package upgrade        | Supported package rollback or forward repair              |
| Certificate renewal          | Restore eligible prior certificate or issue a replacement |
| Access grant change          | Reconcile exact effective permissions                     |
| Kubernetes provisioning      | Assess partial topology and prepare qualified recovery    |
| Database migration           | Supported downgrade, restore or forward migration         |

Tidak semua operation reversible. Tidak semua rollback mengembalikan seluruh previous state.

## **15. Existing Resolver rollback contract**

Source `resolver_contracts.py` sudah memiliki:

```python
rollback_plan: Mapping[str, Any] | None = None

rollback_reference: str | None = None
```

Existing Domain 10 documentation juga secara eksplisit menyatakan bahwa rollback metadata dapat disimpan, tetapi automatic compensation tidak dijalankan oleh existing contract.

Ini sudah merupakan foundation yang tepat.

| Existing contract    | Responsibility                                             |
| -------------------- | ---------------------------------------------------------- |
| `dry_run()`          | Assess proposed operation and applicable rollback metadata |
| `execute()`          | Perform qualified native operation                         |
| `verify()`           | Assess actual operational outcome                          |
| `rollback_plan`      | Describe applicable recovery possibility                   |
| `rollback_reference` | Reference qualified recovery material                      |

Aku tidak merekomendasikan menambahkan mandatory `rollback()` method ke seluruh Resolver adapters.

Operation yang memang memiliki supported compensation dapat menggunakan separately qualified native operation contract.

## **16. Recovery capability classification**

Setiap mutation operation sebaiknya memiliki documented recovery capability.

| Recovery capability | Meaning                                    |
| ------------------- | ------------------------------------------ |
| Reversible          | Supported previous-state restoration       |
| Compensatable       | Supported corrective operation             |
| Forward recoverable | Safe continuation or repair supported      |
| Restore dependent   | Requires qualified backup or snapshot      |
| Non-reversible      | Previous state cannot reliably be restored |
| Unqualified         | Recovery semantics not yet established     |

Ini merupakan proposed operation qualification metadata, bukan GitHub taxonomy atau mandatory database enum baru.

### **Important rule**

Keberadaan backup, snapshot atau rollback reference tidak otomatis membuktikan bahwa recovery aman.

Applicable recovery material harus memiliki identity, compatibility, integrity, currentness dan restoration semantics yang qualified.

## **17. Compensation governance**

Compensation merupakan infrastructure mutation baru, bukan sekadar bagian dari error handler.

**Original Operation Failed**

Preserve original execution and evidence

**Recovery Assessment**

Determine actual state and supported recovery options

**Recovery Intent**

Bind exact corrective operation and target scope

**Applicable Authorization**

Evaluate approved policy or human decision

**Recovery Admission**

Revalidate runtime, credentials, safety and target ownership

**Native Recovery Execution**

Execute through the owning domain

**Independent Verification**

Establish actual recovered state

Recovery dapat dipersiapkan secara otomatis. Execution authority harus tetap mengikuti applicable governance contract.

Untuk future narrowly scoped automatic compensation, policy harus secara eksplisit mengizinkan recovery operation tersebut, bukan hanya original mutation.

Existing #995 memberikan precedent untuk future policy-scoped automation yang tetap membutuhkan human acceptance terhadap policy revision dan live qualification.

## **18. Rollback safety**

Rollback harus diblokir apabila applicable prerequisites tidak terpenuhi.

| Condition                        | Required behavior                |
| -------------------------------- | -------------------------------- |
| Previous state unavailable       | Block unsupported rollback       |
| Target identity changed          | Reconcile identity               |
| Concurrent mutation detected     | Retain conflict protection       |
| Backup integrity unknown         | Verify recovery material         |
| Version incompatible             | Block                            |
| Original operation still active  | Establish safe cessation         |
| Recovery authority expired       | Reevaluate authorization         |
| Irreversible data transformation | Use supported recovery procedure |

Tidak boleh ada generic automatic rollback hanya karena `JobExecution.status == failed`.

## **19. Cessation and recovery hold**

ACT15 sudah menetapkan bahwa worker loss dan lease expiry bukan bukti actual cessation.

ACT16 memperjelas hubungan antara cessation assessment, reconciliation dan release.

| Evidence                      | What it establishes                    |
| ----------------------------- | -------------------------------------- |
| Worker heartbeat lost         | Worker activity no longer current      |
| Broker revoke                 | Delivery or interruption request       |
| Local process stopped         | Applicable local execution stopped     |
| Signed cessation assertion    | Assertion authenticity and correlation |
| Remote descendant observation | Applicable remote execution state      |
| Infrastructure readback       | Actual resource state                  |
| Qualified reconciliation      | Applicable recovery disposition        |

Existing signed assertion contract sengaja mengembalikan:

```plaintext
worker_stopped_verified = False
provisioning_verified   = False
reservation_released    = False
```

Ketiga flags tersebut tidak boleh diubah menjadi `True` hanya karena signature verification berhasil.

## **20. Historical merged PR review**

Dua merged PR berikut telah diperiksa kembali pada ACT16.

| Merged PR                                                                | Established boundary                                                                                        |
| ------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------- |
| [#5349](https://github.com/OXY7O/KAORI/pull/5349?utm_source=chatgpt.com) | Durable recovery hold, independent recovery owner, retained target claims and transactional audit           |
| [#5504](https://github.com/OXY7O/KAORI/pull/5504?utm_source=chatgpt.com) | Fresh signed cessation assertion correlated with canonical recovery hold, without claiming actual cessation |

Keduanya memperkuat separation antara evidence preparation dan actual recovery authorization.

Reference #5483 ditemukan pada source partial verification staging, tetapi lookup sebagai PR tidak ditemukan. Karena itu, aku tidak menganggap #5483 sebagai verified merged PR.

## **21. Target claim release**

Source review terhadap `release_review_targets()` menemukan protection yang sangat spesifik.

Existing function:

- Memerlukan applicable explicit permissions dan original Plan maker.
- Memeriksa exact seven target claims.
- Menggunakan Plan-before-claim locking order.
- Menolak release apabila durable Run adoption sudah ada.
- Menolak release apabila child execution sudah ada, termasuk terminal execution.
- Melakukan release dan mandatory audit dalam satu transaction.

Dengan demikian, existing review-only release tidak boleh digunakan sebagai recovery API.

### **Target release architecture**

**Active Target Reservation**

Exact operation and resource identity

**Never dispatched**

No adoption or child execution

Existing review-only release contract

**Adopted Run**

Execution may have started

Domain-owned terminal reconciliation

**Qualified Release**

Applicable evidence, authority, locking and audit

Untuk adopted Run, target release membutuhkan dedicated domain reconciliation contract.

Tidak boleh membuat universal `Force Unlock` action yang melewati safety boundaries.

## **22. Recovery authorization**

Recovery membutuhkan authority yang berbeda berdasarkan tindakan.

| Action                     | Authority                                 |
| -------------------------- | ----------------------------------------- |
| Read current evidence      | Scoped observation permission             |
| Record recovery assessment | Applicable recovery authority             |
| Prepare recovery Plan      | Applicable domain planning permission     |
| Approve recovery mutation  | Applicable governance and maker-checker   |
| Start native recovery      | Fresh execution admission                 |
| Accept residual risk       | Central Intelligence exception governance |
| Release target claims      | Qualified domain release authority        |

Existing independent recovery owner tidak otomatis memiliki seluruh permissions tersebut.

KAORI juga tidak perlu meminta repeated approval untuk read-only evidence refresh atau technical preparation yang sudah berada dalam qualified scope.

## **23. Accepted Risk boundaries**

Closed architecture issue #900 menetapkan Accepted Risk sebagai central Intelligence responsibility.

Accepted Risk bukan recovery mechanism dan bukan bukti bahwa remediation berhasil.

**Verified Remediation**

Underlying condition corrected

Current evidence supports closure

Technical compliance may be restored

**Accepted Risk**

Underlying condition may remain

Residual risk explicitly accepted

Technical noncompliance remains visible

Accepted Risk tidak boleh:

- Mengubah unknown outcome menjadi verified.
- Menghapus unresolved recovery hold.
- Melepaskan target claims.
- Menghidupkan kembali consumed execution authorization.
- Mengizinkan unsupported rollback.
- Mengubah technical noncompliance menjadi compliance.

Exception expiry juga harus menyebabkan applicable reassessment, bukan automatic mutation.

## **24. Remediation closure**

Existing Resolver service memanggil `close_case_from_automation_verification()` ketika adapter menghasilkan `verified` dan Decision evidence memiliki `alert_case_id`.

Ini menunjukkan bahwa verification-driven closure sudah menjadi existing architecture pattern.

Namun, ada perbedaan antara beberapa closure dimensions.

| Closure dimension           | Required evidence                  |
| --------------------------- | ---------------------------------- |
| Job completion              | Canonical processing result        |
| Native execution completion | Qualified native outcome           |
| Remediation verification    | Intended corrective outcome        |
| Finding resolution          | Applicable current rule assessment |
| AlertCase closure           | Qualified case lifecycle contract  |
| Recovery completion         | Applicable reconciliation evidence |
| Risk acceptance             | Explicit governance decision       |

Satu successful remediation execution belum tentu menyelesaikan seluruh findings yang berkaitan dengan resource tersebut.

### **Existing issue #1511**

Issue ini secara eksplisit menetapkan bahwa missing findings pada stale atau uncollected evidence tidak boleh menghasilkan synthetic Resolved state.

Prinsip tersebut harus digunakan juga pada remediation closure.

**Absence of evidence is not evidence of recovery.**

## **25. Remediation closure example**

**Finding detected**

Workload is unhealthy

**Decision approved**

Qualified restart authorized

**Native restart completed**

Provider accepted the operation

**Independent verification**

Expected workload readiness established

**Finding reassessment**

Applicable rule evaluated against current evidence

**Remediation closure**

Applicable case and finding contracts satisfied

Illustrative qualified remediation lifecycle, not a claim that autonomous restart is currently enabled.

## **26. Source audit — verification consistency**

Review terhadap `verify_resolver_execution()` menemukan beberapa areas yang perlu diperiksa lebih mendalam.

| Observation                                    | Required audit                                                       |
| ---------------------------------------------- | -------------------------------------------------------------------- |
| Verification uses persisted execution result   | Validate exact result and target binding                             |
| Adapter resolved by action key                 | Verify operation revision and compatibility currentness              |
| Verification updates `result_json`             | Verify concurrent callback protection                                |
| Verified result clears previous errors         | Verify late-result transition semantics                              |
| Verified result invokes AlertCase closure      | Verify exact case identity and closure eligibility                   |
| Normal verification requires succeeded journal | Verify separate reconciliation for partial or failed native outcomes |

Inspected verification function belum memperlihatkan explicit terminal verification-state guard atau row lock pada entry point.

Hal ini merupakan candidate concurrency and monotonicity gap. Belum dapat disimpulkan sebagai confirmed defect tanpa complete caller graph, transaction behavior dan regression tests.

### **Proposed verification consistency rules**

| Scenario                             | Expected behavior                                        |
| ------------------------------------ | -------------------------------------------------------- |
| Duplicate verified callback          | Idempotent handling                                      |
| Late pending callback after verified | No unauthorized regression                               |
| Concurrent verification attempts     | Consistent committed evidence                            |
| Target UID changed                   | Reject original target verification                      |
| Native result tampered               | Reject evidence                                          |
| Verification deadline exhausted      | Preserve historical outcome                              |
| Later qualified observation          | Record through applicable reassessment or reconciliation |
| AlertCase already closed             | No duplicate closure side effect                         |

Historical execution verification dan ongoing operational health harus tetap berbeda. Resource yang kembali unhealthy setelah verified remediation dapat menghasilkan new finding tanpa menulis ulang historical execution outcome.

## **27. Cross-domain recovery ownership**

| Domain                    | Native recovery responsibility                       |
| ------------------------- | ---------------------------------------------------- |
| Kubernetes                | Workload and cluster lifecycle reconciliation        |
| Infrastructure Automation | Ansible, Kubespray and Linux recovery                |
| Secrets & PKI             | Credential, certificate and trust lifecycle recovery |
| Artifact Registry         | Artifact and registry-native recovery                |
| Object Storage            | Object, version and replication recovery             |
| Backup & Recovery         | Qualified restoration                                |
| Access Control            | Effective entitlement reconciliation                 |
| Integrations              | Provider connectivity and configuration recovery     |
| Jobs & Executions         | Safe processing and delivery recovery                |
| Intelligence              | Findings, recommendations and Accepted Risk          |
| Automation Control        | Governed coordination and execution assurance        |

Future Remediation Management menjadi operational workspace untuk corrective intent dan recovery coordination. Detail ownership-nya akan dibahas pada domain tersendiri.

Automation Control tidak perlu mengambil alih seluruh native recovery implementations.

## **28. Automatic recovery maturity**

Aku merekomendasikan incremental recovery capability berdasarkan qualification.

L0

**Observe**

Collect actual operational state

L1

**Verify**

Assess outcome against applicable acceptance

L2

**Assess Recovery**

Determine supported recovery options

L3

**Prepare Recovery**

Materialize exact recovery intent

L4

**Governed Recovery**

Execute with applicable human authorization

L5

**Policy-scoped Recovery**

Future narrowly qualified automatic recovery

Ini merupakan proposed architecture maturity rubric, bukan existing GitHub Project taxonomy atau klaim current implementation maturity.

Target jangka panjang adalah semakin sedikit routine operator intervention, tanpa mengurangi safety dan accountability.

## **29. Violet UI — Verification & Recovery**

Tidak perlu membuat sidebar menu baru untuk Verification dan Recovery.

Gunakan existing Automation Control Execution workspace, canonical Jobs detail dan contextual links menuju owning domain.

# **Automation Control**

Review execution outcomes and operational assurance.

Overview

Runbooks

Decisions

Execution

Readiness

Verified

# **1**

Awaiting Verification

# **2**

Recovery Attention

# **2**

**Execution Assurance**

Review native outcomes, verification and recovery posture.Kubespray ProvisioningDevelopmentAwaiting verificationKubernetes Deployment RestartStagingVerifiedInterrupted Infrastructure ApplyDevelopmentRecovery requiredLinux Package MaintenanceStagingRecovery assessmentCertificate RenewalProductionAwaiting verification

Showing 1–5 of 5Rows: 5

**Kubespray Provisioning**

Native execution completed; applicable independent acceptance evidence remains incomplete.

Native outcome

Completed

Verification

Pending

Recovery

Not required

Target claims

Retained

Applicable next action

View verification

Interactive conceptual preview using illustrative records. Select an execution to inspect its assurance posture.

Actual implementation tetap mengikuti Violet shared Hero, Content Tabs, table primitives, default pagination 5, HTMX, responsive layout, light/dark mode dan scoped visibility.

## **30. Recovery decision simulator**

**Protected Mutation Recovery Assessment**

Illustrative decision model, not a live recovery authorization engine.

Native outcome

Completed

Partial outcome

Unknown outcome

Applicable execution cessation established

Intended operational outcome independently verified

Residual risk accepted

## **Recovery hold**

Applicable target claims remain protected. Establish execution cessation and reconcile actual state.\


## **31. Architecture audit findings**

| ID        | Candidate finding                                               | Audit priority |
| --------- | --------------------------------------------------------------- | -------------- |
| ACT16-G01 | Verification concurrency and terminal-state consistency         | High           |
| ACT16-G02 | Exact adapter revision and verification context binding         | High           |
| ACT16-G03 | Verification unavailable versus observed infrastructure failure | High           |
| ACT16-G04 | Partial and failed native outcome reconciliation coverage       | High           |
| ACT16-G05 | Independent verification evidence completeness                  | High           |
| ACT16-G06 | Verification retry delivery and canonical Jobs coverage         | High           |
| ACT16-G07 | AlertCase closure identity, currentness and idempotency         | High           |
| ACT16-G08 | Actual cessation versus signed assertion                        | High           |
| ACT16-G09 | Adopted Run terminal reconciliation and target release          | High           |
| ACT16-G10 | Compensation capability qualification                           | High           |
| ACT16-G11 | Accepted Risk separation from technical recovery                | High           |
| ACT16-G12 | Recovery authority and scoped visibility                        | High           |
| ACT16-G13 | Evidence retention across recovery chains                       | Review         |
| ACT16-G14 | Native rollback and restore compatibility                       | Review         |

Audit priority tersebut bukan actual GitHub Project priority.

G05, G08 dan G09 berhubungan dengan existing Kubernetes lifecycle requirements. Kita harus menggunakan existing implementation issues dan tidak membuat duplicate workstream.

## **32. Testing and qualification**

| Test scenario                        | Required result                              |
| ------------------------------------ | -------------------------------------------- |
| Native success without verification  | No false verified outcome                    |
| Provider evidence unavailable        | Unknown condition represented accurately     |
| Duplicate verification delivery      | Idempotent result                            |
| Concurrent verification callbacks    | Consistent committed state                   |
| Late pending verification            | No unauthorized terminal regression          |
| Resource UID changed                 | Exact identity verification rejected         |
| Partial native mutation              | Qualified reconciliation required            |
| Unsupported rollback                 | Execution blocked                            |
| Consumed original authorization      | No compensation replay                       |
| Signed cessation claim only          | No false cessation acceptance                |
| Recovery hold active                 | Target claims retained                       |
| Review-only release with adopted Run | Rejected                                     |
| Accepted Risk applied                | No automatic claim release                   |
| Stale finding evidence               | No synthetic resolution                      |
| Mandatory audit failure              | Protected transaction fails closed           |
| Successful recovery                  | Applicable independent verification required |

Untuk future implementation, jalankan test discovery di local DevContainer:

```bash
git ls-files tests | grep -Ei \
'verification|readback|rollback|compensat|reconcil|cessation|recovery|reservation|alert_case|accepted_risk'
```

Existing canonical lifecycle regression tests tetap perlu dipertahankan:

```bash
python -m pytest -q \
  tests/jobs/test_job_terminal_state_monotonicity.py \
  tests/contracts/jobs/test_job_terminal_state_contract.py
```

Setelah actual focused test paths diverifikasi, gunakan existing pytest suites, Ruff, Pyright, djlint, Developer Check dan Full Admission.

Real PostgreSQL concurrency, native provider readback, worker interruption dan staging/UAT tetap diperlukan. Synthetic signed evidence dan mocked provider responses saja tidak cukup untuk membuktikan actual recovery safety.

## **33. Dependency-driven delivery**

| Phase | Scope                                                     |
| ----- | --------------------------------------------------------- |
| 1     | Preserve existing verification and recovery boundaries    |
| 2     | Complete first verified Kubernetes lifecycle              |
| 3     | Audit Resolver verification and closure call graph        |
| 4     | Qualify verification concurrency and currentness          |
| 5     | Consolidate domain-specific reconciliation contracts      |
| 6     | Qualify supported compensation and rollback operations    |
| 7     | Improve recovery preparation and operational presentation |
| 8     | Integrate applicable recovery authority and Work Inbox    |
| 9     | Extend cross-domain remediation closure                   |
| 10    | Qualify narrowly scoped automatic recovery                |

Tidak ada universal rollback engine, new recovery service atau additional generalized prerequisite untuk #5172.

Existing first-cluster verification dan recovery acceptance requirements tetap wajib diselesaikan.

## **34. Proposed ACT16 decision**

| Decision                  | Recommendation                                |
| ------------------------- | --------------------------------------------- |
| Architecture              | Federated Verification & Governed Recovery    |
| Verification              | Independent applicable evidence               |
| Native outcome            | Preserve domain semantics                     |
| Verification statuses     | Reuse existing contract                       |
| Verification retry        | Separate from mutation retry                  |
| Reconciliation            | Domain-owned                                  |
| Rollback                  | Capability-specific                           |
| Compensation              | Separately governed mutation                  |
| Recovery preparation      | Automatic when qualified                      |
| Recovery execution        | Applicable fresh admission                    |
| Cessation                 | Independent qualified evidence                |
| Recovery hold             | Preserve unresolved safety conditions         |
| Target release            | Qualified domain reconciliation               |
| Accepted Risk             | Central Intelligence                          |
| Remediation closure       | Evidence-driven                               |
| Human intervention        | Risk-proportionate                            |
| Recovery UI               | Existing workspaces and contextual navigation |
| Public terminal           | Not required                                  |
| Universal rollback engine | Not required                                  |

## **35. Review status and limitations**

Actual Resolver execution and verification services, verification task retry configuration, native outcome contract, independent Kubernetes API readback, partial evidence staging, registration candidate, cessation assertion, recovery hold dan target reservation release telah diperiksa.

Closed issue #900, applicable open issues #4801, #5500, #770, #1511, #995 serta merged PR #5349 dan #5504 telah diperiksa kembali.

**Outstanding review:** complete AlertCase closure implementation, Accepted Risk enforcement call graph, native Resolver adapter verification behavior, adopted Run terminal release writer, full compensation implementation inventory dan actual runtime recovery qualification belum diverifikasi secara menyeluruh.

Lookup #5483 sebagai PR menghasilkan not found; tidak ada klaim bahwa PR tersebut sudah merged.

Five-layer verification model, recovery capability classification, maturity rubric, compensation governance composition dan conceptual UI merupakan rekomendasi architecture yang masih menunggu persetujuanmu.

Tidak ada perubahan repository, issue, branch, commit, PR, Project metadata atau runtime. Tidak ada tests yang dijalankan. **Implementation belum dimulai.**

## **ACT16 — Architecture decision**

**A — Centralized Verification & Rollback**

Central verification engine dan generic rollback workflow untuk seluruh automation operations.

**B — Federated Verification, Compensation & Governed Recovery**

Independent verification, native reconciliation, capability-specific compensation, protected recovery hold, qualified target release, central Accepted Risk governance dan evidence-driven remediation closure.

Rekomendasi: BSetujui & lanjut ACT17&#x20;

**Automation Control Design Progress**

## **15/20**

75% accepted

ACT01

ACT02

ACT03

ACT04

ACT05

ACT06

ACT07

ACT08

ACT09

ACT10

ACT11

ACT12

ACT13

ACT14

ACT15

ACT16

ACT17

ACT18

ACT19

ACT20

ACT01–ACT15 accepted · ACT16 pending acceptance · Implementation not started
