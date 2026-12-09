# KAORI Testing

KAORI uses a layered release test strategy covering contracts, migrations, unit, functional, integration, security, rendering, and end-to-end evidence. The canonical release entry point is:

```bash
python scripts/verify_final_release.py --all --runtime
```


## Testing signing material

The explicit Flask `testing` profile uses `TEST_SECRET_KEY` and its existing synthetic default, independently of the deployed Flask signing-key file selector. It does not consume deployment signing-key files or their pinned versions. Protected-file startup qualification remains covered by dedicated positive and denial tests; production and development retain their configured source and reject mixed material.

The testing profile also selects its independent test database, Redis/Celery,
integration encryption keyring and Resolver signing material without reading
protected deployment files. Existing ENV-based CI configuration remains
supported. When the inherited deployment uses protected Redis material,
the testing default is an in-process Celery broker/result backend and memory
rate limiting; this is suitable for source/contract tests, not cross-process
worker evidence. Supply isolated test services explicitly through
`TEST_REDIS_URL`, `TEST_CELERY_BROKER_URL`, `TEST_CELERY_RESULT_BACKEND` and
`TEST_RATELIMIT_STORAGE_URI` for broker-dependent validation. The optional
`TEST_INTEGRATION_CREDENTIAL_KEY`, `TEST_INTEGRATION_CREDENTIAL_PREVIOUS_KEYS`
and `TEST_RESOLVER_TOKEN_SIGNING_KEY` select synthetic test keys.
Never point testing configuration at deployment data or production workers.
The canonical CI service compose remains the authority for Full Admission.

## Reading Developer Check and Full Admission coverage

**A small number of green gate rows does not mean only that many tests were run.** Each named verifier may inspect many modules, functions, templates, revisions and source contracts. Developer Check lists only checks **actually selected by changed-path routing**, including exact commands, elapsed durations, executed outcomes and the focused pytest path selection in the GitHub Step Summary. During execution, expand the relevant GitHub Actions step to see the current check's command and native diagnostic stdout, with a 60-second heartbeat for long-running commands. A check not selected is NOT RUN, not PASS. Do not divide selected-check counts by application domains as a proxy for coverage.

Full Admission owns the comprehensive release suite. Its Static & Governance execution summary enumerates individual existing verifiers and links to the short-lived, complete per-verifier log artifact even after success. During Full Admission execution, the expanded Static step also shows per-verifier commands and bounded successful PASS details; long-running static and captured pytest jobs expose heartbeats without inventing interim counts. A complete raw verifier log is retained as diagnostic evidence instead of being dumped into GitHub's live console. The release-surface registry is a distinct source-registration inventory, not a test result. Executed tests are counted by pytest/JUnit and taxonomy; security scans, frontend build/verification and Runtime & DAST are separate outcome/evidence boundaries. A green Developer Check never replaces the frozen-candidate Full Admission or human UAT.

Keep established `verify_*` file names and contract test modules as canonical programmatic identities until a complete reference/compatibility migration is separately authorized. Prefer precise human-readable labels and exact source commands in CI output to renaming scripts only for appearance. The regular release CLI's quiet PASS and detailed FAIL remain in force.

## Scenario-driven QA and UAT acceptance

This section owns the reusable **scenario specification and execution-record contract** for KAORI. It extends, rather than replaces, the test taxonomy in `tests/README.md`, the Playwright/Visual QA authorities (#222/#543), and the immutable delivery/UAT workflow. ISO/IEC/IEEE 29119 test documentation, risk-based testing, and Given/When/Then are design references, not a requirement to install another test runner.

**One specification can be executed many times; one execution belongs to one candidate and environment.** Machine test outcomes are not human acceptance decisions. A green source gate proves its selected automated assertions, not that every product scenario was exercised or a human accepted the product.

### Operating cadence — Dev Container UAT to automated regression

Use this default progression when reviewing an existing or newly changed KAORI capability. **Do not delay scoped operator UAT solely because the retrospective Gherkin catalog is not yet automated**; equally, do not treat a manual approval as an automated scenario PASS or release-wide acceptance. #1738 owns the capability-first Gherkin catalog, detailed test-case register and coverage matrix; this document owns the process and record contract.

1. **Select the review candidate and scope.** Identify the governing capability Issue, reviewed branch/exact source SHA, environment, actor/role, and relevant provider boundary. During the temporary `kaori/review/staging-uat` Dev Container workbench, retain local review evidence separately from official `kaori/staging` admission.
2. **Execute and capture human UAT.** Exercise the agreed positive journey and risk-relevant denial, validation, empty/degraded, persistence, audit and recovery paths. Record actual observations, screenshots or other sanitized evidence, defects/retests, and explicit reviewer approval or rejection on the owning Issue. State any unexercised scope instead of inventing results.
3. **Codify the acceptance behavior.** Reuse or extend stable `UAT-<CAPABILITY>-NNN` IDs in #1738's existing feature, catalog, case register and coverage matrix. Describe Given/When/Then, preconditions, expected committed KAORI/provider/audit results, isolation, and evidence. A manually accepted workflow can provide requirements and manual evidence; its new Gherkin IDs remain **NOT RUN** for machine attribution until their mapped tests actually execute.
4. **Audit existing executable assertions before writing tests.** Inspect real pytest/Playwright node assertions in the capability-owned test taxonomy. Mark mappings accurately as full, partial, candidate-only, unmapped, human-only, or real-provider-dependent; filename similarity, source presence, previous generic CI PASS and documentation-contract tests alone do not prove scenario coverage.
5. **Automate incrementally by risk.** Prioritize authentication/RBAC, secret disclosure, infrastructure/provider writes, data lifecycle, persistence, failure/recovery and false-success boundaries. Extend existing `tests/ui/` Playwright (#1726) and owning pytest/API/integration/security suites (#1727), using deterministic fixtures, safe cleanup and approved provider sandboxes. Do not introduce Cucumber, `pytest-bdd`, new pytest markers or a second runner.
6. **Execute and attribute evidence when authorized.** Under an issue-linked work branch and the existing targeted validation plan, run the selected tests and record per-scenario node IDs, actual PASS/FAIL/BLOCKED/NOT RUN/N/A/SKIP, exact candidate SHA/tree, runner, timestamp, JUnit/trace/screenshot and applicable DB/provider/audit read-back. A simulated provider test proves only its simulated boundary. Retests must reference their corrected candidate without erasing earlier results.
7. **Evaluate readiness without auto-approving UAT.** #1728 owns future machine evaluation of required execution/evidence completeness at the approved delivery boundary. Required NOT RUN, BLOCKED, SKIP, missing/wrong-candidate evidence and unresolved blocking defects remain visible and fail closed where mandatory. Only an authorized human can record acceptance for the explicitly reviewed scope; release/promotion follow the existing Developer Check, Full Admission, staging/UAT and immutable-candidate governance, never the temporary review branch as a substitute.

**Operational ownership:** continue the Dev Container UAT feedback loop and Gherkin backfill in parallel; schedule missing executable regression coverage through bounded child Issues rather than turning #1724/#1738 into a monolithic implementation. Preserve manual approval as scoped historical evidence even when broader automation is pending. Update the capability's scenario and coverage records after findings, but never rewrite an old execution outcome into PASS. Follow the maintainer's explicit CI/CD hold until official admission is authorized.

### Reusable scenario specification

Record the following once per scenario, and maintain it when the capability contract changes:

| Field | Required specification |
| --- | --- |
| Scenario identity | Stable, capability-owned ID (for example `UAT-TEN-001`), concise title, owning Issue/requirement and affected capability |
| Classification | Positive or negative and applicable boundary, authorization, failure, recovery, or state-transition dimension |
| Risk and purpose | Concrete product/operational invariant and why the outcome matters; prioritize provider writes, access, persistence, secrets, and misleading success |
| Preconditions | User/role, fixture, environment, provider availability and baseline object identities or committed state |
| Action | Human-reproducible steps or Given/When/Then behavior, including clicks/inputs or service/API calls |
| Expected result | Observable UI/API response **and** applicable KAORI committed state, external authoritative provider state, security boundary and Audit evidence |
| Execution mapping | One or more owning pytest/Playwright node IDs or existing suite paths, plus an explicit human-only/real-provider gap when automation cannot prove the expectation |
| Isolation | Test identities, fixture setup, allowed provider mutation, cleanup/read-back and required safeguards |

A scenario ID is a **traceability identifier**, not a pytest marker, new directory taxonomy, Project field, or alternative CI result vocabulary. Keep scenario ownership in the existing capability test suite; link implementation tests in the owning Issue/PR. Use the existing `tests/ui/` Playwright harness for browser interactions, not an additional JavaScript/Cucumber runner.

For a mutable operation, cover a representative positive flow and risk-relevant negative flow(s), including rejected authorization/invalid identity/stale preflight, no unintended provider or database side effects, and no false success. For read-only or low-risk behavior, document why a classification is inapplicable instead of manufacturing tests. Include boundary and failure/recovery scenarios where operational impact warrants them. No blanket numeric pass or coverage percentage replaces this risk decision.

For UI changes, executable assertions should cover real interactions (navigation, click, fill/select, validation, submit, HTMX updates, dialogs, filters, pagination, feedback and outcome) together with applicable Violet/shared-component invariants, light/dark, viewport, keyboard, blocked/degraded/empty states and post-interaction screenshots. Reuse the #543 visual inventory, reviewed baselines and six canonical viewports; a correct screenshot alone does not establish functional correctness, and a visual baseline alone does not establish good design.

For non-UI mutations, verify transaction boundaries, authorization, persistence, audit/correlation and provider pre/post state. Deterministic fake-provider PASS must be identified as **simulated** evidence; do not present it as a real-provider UAT pass. External provider mutation requires an approved isolated/disposable fixture or separately governed operator approval, cleanup, read-back and recovery procedure.

### Example scenario pair — Native Namespace adoption

The following are **specification examples**, not claims of UAT execution or proof that these paths have passed. Use the currently approved Tenant (#125) and provider-adoption contract when implementing executable tests.

**`UAT-TEN-001` — Positive: adopt an existing Native Namespace**

```gherkin
Given an existing Kubernetes Namespace is not governed by KAORI
And a permitted operator completed a fresh identity-bound Preflight
When the operator confirms adoption of the verified Namespace
Then exactly one matching adopted Namespace generation is committed
And the provider identity remains authoritative and unchanged except for explicitly approved writes
And Activity Audit correctly reports the performed operation
```

**`UAT-TEN-002` — Negative: reject a stale Native Namespace Preflight**

```gherkin
Given a Namespace was discovered using its verified UID and resourceVersion
And its resourceVersion changed after Preflight
When the operator submits the stale adoption request
Then KAORI rejects the stale operation with actionable feedback
And no new adopted Tenant or Namespace state is committed
And no unauthorized provider mutation or false-success audit is produced
```

Both scenarios may map to multiple existing tests: browser actions and messaging, domain/service validation, database/audit persistence, security authorization, and controlled provider read-back. A UI PASS is not a substitute for database/provider assertions.

### Per-run execution record

For **every actual execution**, retain a record separate from the reusable specification:

| Field | Required execution evidence |
| --- | --- |
| Identity | Scenario ID and version/reference, relevant test node IDs, linked Issue/PR and findings |
| Candidate | Source commit SHA and source tree SHA; validation profile/authority when reused; OCI digest and release identity for server-deployed UAT |
| Environment | Local DevContainer versus `kaori/staging`/UAT, target URL where relevant, provider kind and simulated versus real-provider boundary |
| Execution | Test runner or human tester, timestamp, attempt, fixtures/role and actual steps or automated command |
| Result | Actual observation/assertions versus expected result; explicit PASS, FAIL, BLOCKED, NOT RUN, N/A or runner SKIP |
| Evidence | JUnit/test output, browser screenshot/trace, sanitized logs, Activity correlation, DB and provider read-back where applicable |
| Findings and retest | Linked defect Issue, impact, mitigation/retest decision, previous attempt identity and exact fixed candidate |

Interpret execution outcomes as follows:

- **PASS:** the intended scenario ran, applicable assertions were verified and required evidence is attributable to the tested candidate.
- **FAIL:** observed behavior violates an expected outcome. Record the finding and preserve failure evidence.
- **BLOCKED:** the scenario could not safely execute because a prerequisite, provider authority or dependency was unavailable; do not infer product behavior.
- **NOT RUN:** no execution occurred on the selected candidate.
- **N/A:** a scenario/classification is genuinely inapplicable with an explicit reason **accepted by the reviewer**, not a way to bypass an inconvenient test.
- **SKIP:** the runner skipped the test; report this separately from a reviewed N/A. For example, missing `KAORI_UI_BASE_URL` cannot be counted as an executed mandatory browser PASS.

Retried/flaky executions remain separately identifiable and do not overwrite earlier failure evidence. A scenario executed on a different source tree or deployed digest is not interchangeable with the selected candidate. A real external provider UAT requirement remains BLOCKED/NOT RUN until actual authorized provider evidence exists; mocks cannot satisfy it.

Use the **existing JUnit, pytest/Playwright screenshot/trace, CI artifact and Issue/PR evidence paths**. Do not place credentials, kubeconfigs, tokens, secrets, personal data, or sensitive provider material in published artifacts. Keep evidence concise and tied to the source SHA, not just a mutable branch name. Later automated evaluation of mandatory coverage and report generation is owned by #1728; this documentation change does **not** secretly add a new release gate.

### Human acceptance record

Human acceptance is **separate from the machine execution results**. Record it as explicit Issue/PR UAT evidence for the selected candidate:

| Field | Required reviewer record |
| --- | --- |
| Scope | Candidate source SHA/tree and, for server UAT, exact immutable OCI digest; capability, environment and mandatory scenario set |
| Coverage | Executed positive/negative cases, missing/blocked/skipped cases, approved N/A reasons and human-only review |
| Findings | Remaining defects, security/operational risks and remediation/acceptance disposition |
| Decision | Named authorized human reviewer, review time, **accepted / not accepted / pending**, reason and linked evidence |
| Lineage | Any new candidate after a correction requires an impact assessment and repeat of affected tests; never silently reuse invalidated acceptance |

A machine may recommend acceptance readiness but **cannot approve itself or impersonate a human reviewer**. The governing Project Status taxonomy remains unchanged (UAT until the existing completion conditions are satisfied). Do not mark an unfinished or mandatory-SKIP scenario PASS based only on an aggregate pytest/CI exit code.

### Example execution and human acceptance records — Tenant Adoption

These are **unexecuted record examples for #1725**, corresponding to the two reusable Tenant Adoption scenarios above and the #1738 scenario catalog. They show how to record missing evidence without fabricating an execution or a human sign-off. Replace the unselected values only after a real authorized run. The scenario specification remains stable; append one run record per actual attempt and a separate reviewer decision rather than overwriting historical outcomes.

#### `UAT-TEN-001` — positive adoption: execution record

| Field | Example record, not execution evidence |
| --- | --- |
| Scenario/version/authority | `UAT-TEN-001`; specification in this document and #1738; Tenant Adoption #125 |
| Test mapping | Candidate browser/domain/provider assertion owners: `tests/ui/`, `tests/kubernetes/tenant/`; **node IDs unverified**, not executed |
| Candidate source commit/tree | Not selected / not selected; no exact candidate validated |
| Delivery identity | Not deployed; OCI digest **not available**; no server UAT claimed |
| Environment/provider | No UAT environment selected; Native Kubernetes provider requirement **real-provider evidence pending** (simulated tests cannot substitute) |
| Runner/actor/time/attempt | Not assigned / not assigned / not recorded / no attempt |
| Setup/cleanup | Governed disposable Namespace, authorized operator, preflight UID/resourceVersion, read-back and cleanup: **not provisioned** |
| Actual action/observation | Adoption was **not attempted**; there are no observed UI, committed KAORI, Kubernetes or Activity Audit outcomes |
| Execution status | **NOT RUN** — required identity-bound adoption, side-effect and audit assertions remain unverified |
| Evidence references | **None** — no JUnit, screenshot, trace, sanitized log, DB/provider read-back or Activity correlation |
| Finding/retest/exception | No defect inferred from non-execution; findings and exception approvals **none**; record a new candidate-bound attempt after execution |

#### `UAT-TEN-001` — positive adoption: human acceptance record

| Field | Example reviewer record |
| --- | --- |
| Review scope | `UAT-TEN-001`, exact source SHA/tree **unselected**, UAT environment and deployed digest **unselected** |
| Execution/coverage | Positive adoption **NOT RUN**; provider and audit read-back unavailable; no approved N/A |
| Findings/residual risk | Namespace identity, authorization, committed state and external provider safety not evidenced |
| Reviewer/time | No authorized reviewer decision or timestamp recorded |
| Human decision | **PENDING** — neither accepted nor rejected; machine checks and this example cannot grant acceptance |
| Retest lineage | Pending first run; any later fix requires a fresh source/digest impact assessment and attributable evidence |

#### `UAT-TEN-002` — stale Preflight: execution record

| Field | Example record, not execution evidence |
| --- | --- |
| Scenario/version/authority | `UAT-TEN-002`; specification in this document and #1738; Tenant Adoption #125 |
| Test mapping | Candidate browser/domain/provider rejection owners: `tests/ui/`, `tests/kubernetes/tenant/`; **node IDs unverified**, not executed |
| Candidate source commit/tree | Not selected / not selected; no exact candidate validated |
| Delivery identity | Not deployed; OCI digest **not available**; no server UAT claimed |
| Environment/provider | No UAT environment selected; Native Kubernetes UID/resourceVersion drift and provider read-back **pending** |
| Runner/actor/time/attempt | Not assigned / not assigned / not recorded / no attempt |
| Setup/cleanup | Disposable existing Namespace, prior valid Preflight, controlled resourceVersion change and cleanup: **not provisioned** |
| Actual action/observation | A stale approval was **not submitted**; denial, zero KAORI commit, zero provider mutation and no false-success Activity were **not observed** |
| Execution status | **NOT RUN** — negative authorization/freshness and no-side-effect assertions remain unverified |
| Evidence references | **None** — no JUnit, screenshot, trace, sanitized log, DB/provider read-back or Activity correlation |
| Finding/retest/exception | No defect inferred from non-execution; findings and exception approvals **none**; rerun only within an authorized sandbox |

#### `UAT-TEN-002` — stale Preflight: human acceptance record

| Field | Example reviewer record |
| --- | --- |
| Review scope | `UAT-TEN-002`, exact source SHA/tree **unselected**, UAT environment and deployed digest **unselected** |
| Execution/coverage | Stale-Preflight rejection **NOT RUN**; negative read-back unavailable; no approved N/A or SKIP-to-PASS conversion |
| Findings/residual risk | Potential stale-identity operation and false success are not ruled out by unexecuted examples |
| Reviewer/time | No authorized reviewer decision or timestamp recorded |
| Human decision | **PENDING** — no sign-off without reviewed, exact-candidate negative-path evidence |
| Retest lineage | Pending first run; any later fix requires a fresh source/digest impact assessment and attributable evidence |

These examples remain **NOT RUN / PENDING** even if another unrelated pytest suite or historical release gate is green. A valid future PASS record must replace every unselected identity with the exact commit/tree, environment, tester/time, real assertions and evidence links; a corresponding human decision must be independently attributable to an authorized reviewer. The #1728 enforcement workstream owns machine evaluation of missing mandatory evidence, not these illustrative records.

## Practical test commands

Use the narrowest owning test first, then broaden the evidence before release.

### Developer Check validation plan

Before running broader development validation, resolve the same changed-path plan used by GitHub Actions:

```bash
python scripts/developer_check_plan.py --base kaori/staging --head HEAD
```

The planner is the path/test-selection authority for both Local-First Dev Container work and GitHub Developer Check. It classifies direct capability impact, preserves existing shared/contract widening, and returns deterministic focused pytest paths. Unknown or shared impact widens rather than silently omitting coverage.

Capability-aware routing includes `app/kubernetes/tenant/**` (Tenant behavior and Tenant-owned Kubernetes contracts), `app/artifact_registry/**` and `app/templates/artifact_registry/**` (Artifact Registry behavior/UI and owning `tests/unit/artifact_registry` plus `tests/contracts/artifact_registry`), and `app/storage/object_storage/**`, `app/templates/storage/object_storage/**`, and domain-owned frontend assets (Object Storage behavior/UI and `tests/contracts/storage/object_storage`). Changes to Registry/Harbor and Object Storage integration adapters retain Integration tests **and** select their affected operational-domain contracts. Direct `tests/contracts/artifact_registry/**` changes are part of the canonical contract-family routing, not generic release-only fallback.

These are **focused Developer Check** selections; they do not replace canonical source-wide static/domain verifiers or the complete Full Admission suite at the frozen-candidate boundary. When a path has shared or unknown blast radius, retain existing widening/fail-closed behavior. The release-surface verifier checks that every declared contract evidence path contains executable `test_*.py` modules; successful Static & Governance logs enumerate the release surfaces and their test-module counts.

### Incremental Draft validation (issue #1801)

The canonical Developer Check planner emits `template_paths` and a `template_scope` decision. File-scoped `djlint --check` applies only to **existing, safe, owned leaf HTML templates** under Access, Artifact Registry, Integrations, Intelligence, Kubernetes Tenant, Platform Operations, Reports, Settings, Object Storage, and Welcome, as defined by the canonical planner's `_LEAF_TEMPLATE_PREFIXES` and ownership routes. The planner also selects relevant capability behavior and contract regression tests; shared, unknown, removed, and unsafe template paths widen to full lint and broad contracts. The Object Storage leaf UI path selects `tests/storage/object_storage` and owning contracts rather than unrelated Storage test folders.

Changes to shared template/layout components, unrecognized ownership, removed templates, CI/test authority, or conflicting mixed paths widen to full `app/templates` lint and applicable broad contract tests. A non-authority Markdown-only diff (such as `README.md`) skips CI image/toolchain preparation and heavy validation jobs: the cheap `Route Checks` plus fail-closed `Developer Check` aggregate still execute. CI/security/release/engineering authority docs are deliberately treated as wide changes, not ordinary documentation.

Known leaf-template owners now include Access, Integrations, Intelligence, Platform Operations, Reports, Settings, Welcome, Artifact Registry, Object Storage and Kubernetes Tenant. Domains without proven template ownership continue to use broad lint and contract coverage; the planner does not infer ownership from arbitrary filenames.

For fast local troubleshooting on a **large, already-reviewed candidate**, inspect the latest repair delta without changing the canonical PR-base validation authority:

```bash
python scripts/developer_check_plan.py --base HEAD~1 --head HEAD
```

Run only the selected pytest paths during the repair loop. This command is **diagnostic local feedback only**: PR Developer Check against the actual staging base and frozen-candidate Full Admission remain mandatory. Never use a last-commit delta as final admission evidence.

### Early Visual QA impact route

Welcome content, the shared Hero/layout, global CSS, and application-shell theme changes may invalidate deterministic visual baselines. The planner now selects **only the existing Welcome visual test** at `tests/ui/test_representative_interactions.py::test_welcome_visual_qa_light_and_dark` on those changed-path families and when its baseline manifest or visual-audit helper changes. This runs the existing canonical six-viewport light/dark test under Draft focused pytest rather than discovering a hash mismatch after lengthy Full Admission functional tests. It does not rebaseline, omit any device/theme, or replace the comprehensive browser tests. Changes unrelated to those visual surfaces do not select this focused Playwright check.

Exact-head Full Admission #38798164894 demonstrated the failure mode: 3,106 other functional cases PASS but `welcome-light-mobile` visual hash FAIL after 14m43s of functional test execution. Incident investigation and human-reviewed baseline authority remain tracked under #2196; an actual hash difference is not proof of an acceptable visual change.

This is a **Draft and Pre-Ready cost optimization**; the frozen Ready candidate still undergoes the existing exact-head Developer Check and complete Full Admission. Existing source-wide evidence reuse is restricted to identical source-tree and validation-authority fingerprints with validated lineage. No cross-source-tree or per-domain admission evidence reuse is enabled. The tracked measurement and feasibility issues are #1796 and #2194. An unexecuted plan is not test PASS.

### Targeted regression

```bash
python -m pytest -q tests/contracts/access/test_identity_provider_refinement_contract.py
python -m pytest -q tests/settings/test_system_information.py
```

Replace those paths with the owning domain for the change under review.

### Static quality

```bash
bash scripts/quality_gate.sh --static
```

This includes source hygiene, architecture/final-lock verifiers, literal Jinja template-dependency resolution, Ruff check/format, djLint, Pyright, migration graph, import graph, UI contracts, and contract/migration pytest evidence.

**Engineering Quality profiling (#2339):** Successful Static & Governance job logs report one bounded elapsed-time line for each of the 18 existing Engineering Quality checks (Ruff, djLint, Pyright, import/architecture/code-health verifiers). The Foundation and Domain groups retain their quiet per-command success output, and all groups retain their existing aggregate counts and diagnostics. Compare the same verifier across successful exact-head runs on the same runner; distinguish command time from the independent Contract & Migration Safety pytest and from GitHub queue wait. The per-command timing is observability only—not an optimization or permission to suppress a required check.

**Pyright phase breakdown (#2358):** On a successful Full Admission Static & Governance check, Pyright runs with its supported `--stats` option, retaining the same `--project pyrightconfig.json`, basic checking mode, scope, exit code and type diagnostics. The existing static capture helper prints only the final 24 lines of the successful Pyright diagnostic log, including analysis statistics where present, while retaining its full raw output internally. Draft Developer Check retains its original Pyright invocation. Compare file-count and analysis phase timing against the observed Pyright command wall time (Draft 145s, Ready 138s) before proposing caching/parallelism; stats are measurement, not runtime acceleration.


### Functional and security behavior

```bash
bash scripts/quality_gate.sh --tests
```

The full Functional Tests pytest invocation records the **15 slowest test durations** using pytest's existing `--durations=15` option (#2232). It uses the same test selection, fixtures, JUnit `release-suite.xml`, and `run_pytest_capture` diagnostic logs — **no second test run or new profiler**. On a **successful** Full Admission, download the compact `full-admission-functional-timing-<run-id>-<attempt>` artifact (retained for 3 days) and inspect `functional-tests.*.log` for the `slowest durations` section; the existing `Upload Test Diagnostics` artifact continues to retain broader evidence **only on failure**. The success artifact contains just the pytest log, not browser screenshots, traces, or complete test-output directories. Distinguish test setup/call/teardown timing from job queue delay, `npm ci`, CSS setup and runner-resource overhead, which require separate job/log/host measurements. Profiling is observational, not a speedup or permission to suppress slow tests.

### Frontend reproducibility

```bash
bash scripts/quality_gate.sh --frontend
```

### Complete source release gate

```bash
python scripts/verify_final_release.py --all
```

### Runtime-aware final gate

```bash
python scripts/verify_final_release.py --all --runtime
```

The runtime-aware gate additionally requires endpoint-registry evidence and a running Reports worker with the expected queue. Run it only against an environment where those runtime prerequisites are intentionally available.

## Reviewed visual fingerprint and raster stability

The Playwright Visual QA gate remains strict on viewport geometry and the committed `tests/ui/baselines/authenticated-visual.json` manifest. Normal captures compare the existing 128px blurred/24-unit quantized screenshot digest exactly. The proposed #2196 stabilization recognizes **only a one-channel, one-thumbnail-pixel flip at the 8-bit near-white 251/252 quantization boundary**, when correcting that exact channel reproduces the **existing reviewed SHA256**. It emits a warning so the exception remains auditable; two changed channels, non-white changes, geometry mismatches, and missing/changed manifests remain FAIL. There is no baseline regeneration, test skip or change to acceptance authority.

This limited guard is motivated by official runs #38792762830 (baseline PASS) and #38798164894 (same visual source and runner, baseline FAIL): the raw screenshots have identical 390×844 geometry, only 108 of 329,160 pixels differ by at most 2 RGB units, and the quantized thumbnail differs at exactly one channel (240→255) when 251 rounds to 240 versus 252 rounds to 255. The actual and expected images were reviewed against their official retained artifacts. Negative regression cases must prove that meaningful visual changes remain blocked.

**Status:** the guard is a proposed visual QA policy adjustment under #2196 until source/CI validation and explicit human review. Do not interpret a Draft PR or a local pixel comparison as Full Admission PASS.

## Failure policy

- Do not use `--fix` as proof that a release is clean; rerun Ruff without mutation after fixes.
- Do not raise debt ceilings, weaken final-lock verifiers, or skip a failing domain to approve a release.
- Every runtime regression should gain the narrowest practical permanent contract or behavior test.
- After auto-formatting, rerun the affected tests because formatter changes can expose brittle template/string contracts.
- Debug tests under `tests/debug/` are diagnostic only and are excluded from release approval.

## Development test dependencies

Development-only test tooling is declared in `requirements/dev.in` and locked in `requirements/dev.txt`. PDF rendering tests use `pypdf` to inspect generated artifacts; it is intentionally not a production/runtime dependency.

After changing either `.in` dependency file, regenerate the lock files inside the Dev Container:

```bash
pip-compile requirements/base.in --output-file requirements/base.txt
pip-compile requirements/dev.in --output-file requirements/dev.txt
```

Rebuild the Dev Container after dependency-lock changes. For an already-running container, install the updated development lock before rerunning the release suite:

```bash
python -m pip install -r requirements/dev.txt
```

## Collection prerequisites

`python scripts/verify_test_prerequisites.py` runs before the full pytest phase. It fails fast when required development test modules are missing or when two `test_*.py` files share the same basename and would collide under pytest's default import behavior.

Tests are organized under `tests/`; `tests/conftest.py` assigns the canonical purpose marker from the top-level test bucket. Debug tests are excluded from release gates, while E2E tests run in their dedicated release phase.


## Functional test module isolation

Functional characterization tests may load isolated application modules, but they must not leak replacements through `sys.modules` into later tests. Prefer `monkeypatch.setitem(sys.modules, name, module)` for every temporary package/module. Direct `sys.modules[...] = ...` or `sys.modules.setdefault(...)` is allowed only for a standalone loader that snapshots the prior registry state and restores it in `try/finally`.

The release prerequisite verifier scans the functional test buckets (`welcome`, `dashboards`, `analytics`, `inventory`, `governance`, and `kubernetes_operations`) and fails fast when it finds a direct module-registry mutation without an explicit restore boundary. This protects application-factory characterization from order-dependent package stubs.
