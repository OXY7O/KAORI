# Artifact Registry Analytics — Evidence and UX Gap Analysis

**Status:** Source-level implementation audit / Human Visual UAT candidate (2026-11-13)  
**Authority:** Approved Registry architecture `app/templates/artifact_registry/analytics.html` and `app/artifact_registry/{analytics.py,analytics_history.py,presentation_analytics.py}`; #899 (Analytics), #1105/#1122 (cross-domain Analytics), #1097 (navigation), #952 (Alerts), and #900 (central Intelligence).  
**Audience:** KAORI operators, reviewers, and domain implementers.

## Executive finding

Artifact Registry already exposes **Overview + seven focused level-3 routes**: Growth, Capacity, Usage, Risk, Governance, Alerts & Anomalies, and Insights. Normal GETs render a fast committed-state shell and lazy active section. A single ~395-line `_analytics_section.html` owns all seven detailed sections, whereas Kubernetes Analytics splits workspaces among several domain directories and Object Storage Analytics has separate domain partials (Capacity, Performance, Forecast, Top Consumers, Alerts, etc.). This establishes a **presentation/depth gap**, **not a missing-router finding**.

Current worker code also provides real **conditional historical Metrics Source range collection**: `analytics.py::materialize_registry_analytics` uses `collect_registry_metric_history(...)` for non-`current` windows; `analytics_history.py` issues bounded `MetricsConsumer.query_range` calls, classifying `ready/partial/unavailable` with capability/retention gaps. Thus it is **incorrect** to claim all Registry windows merely filter a current snapshot by generated age. The historical #1108 issue describes an earlier baseline; actual provider range readiness and UAT results must still be verified. Current/legacy `current` remains instant evidence, not a historical curve.

In the operator screenshot, **Stale Snapshot**, **0/1 Current** and **Artifact Growth N/A** show that the selected committed evidence is expired or unavailable for this view. They do **not** establish whether the upstream Metrics Source binding is broken, history retention is insufficient, a worker has failed, or the provider simply lacks suitable series. Inspect authoritative source capability, JobExecution status, `time_range` and committed snapshot errors before assigning cause.

## Shared evidence readiness gates — implement before presentation escalation

1. **Source and scope** — Registry integration enabled/active, source capability and binding qualified; worker-held provider/metrics reads only. Selection of All Registries must never imply all providers have usable history.
2. **Generation and freshness** — distinguish eligible/registered, materialized, valid/current, stale-but-readable, failed refresh, partial, unavailable, and unknown. `RegistryAnalyticsSnapshot.status=ready` without valid payload and timestamps is not Current.
3. **Historical evidence** — for measured `1h/6h/12h/24h/7d/30d/60d`, preserve interval, series coverage, source/retention, error reasons, and bounded query sampling; missing measured series is **N/A/Unavailable**, not zero growth, healthy forecast, or a fabricated chart.
4. **Cross-domain joins** — correlate Registry inventory with committed Security, Kubernetes Runtime, Governance and Alert evidence by canonical asset/digest identity and committed generation. Mutable tags have lower confidence. Never turn unsupported or not-collected governance into policy violations.
5. **Action boundary** — Analytics calculates factual review candidates. Intelligence owns Rule Catalog/Recommendations/Accepted Risk; Alertmanager owns alert state; Metrics Source owns metric history; Registry providers own artifact/policy/security observations. No autonomous cleanup or duplicated provider engine.

## Seven-domain evidence and UI matrix

| Domain | Implemented committed read model / current UI | Evidence prerequisites and known gaps | Next bounded delivery authority |
| --- | --- | --- | --- |
| **Growth** | `growth_rows`, `summary_cards`, artifact/storage velocity and stale candidates; materialized deltas from `growth` or measured history | A usable prior materialization or a measured Registry Metrics Source series is needed. Screenshot `N/A` is correct when qualified history is absent. Current view shows per-source delta cards rather than an evidence-backed time-series analysis with coverage/provenance and series quality. | #1108 historical source qualification; new per-domain Growth UI refinement only after measured points are proven |
| **Capacity** | `capacity_outlook`, nearest quota horizon, highest utilization, growth/headroom; project quota forecast table (five records) | Quota and usage must be observed per project, with positive qualified growth for exhaustion forecasts. Missing quota/growth must stay `N/A` / No forecast; never calculate a synthetic horizon. Capacity & Demand dashboard parity issues already exist, but Analytics detail has limited method/coverage context. | #1155/#1161 approved dashboard capacity grammar; #1108 measured quota/usage history |
| **Usage** | Runtime-used artifact/binding counts, observed pull activity, stale candidate count, per-project pull activity rows | Worker metrics `project_pull_count` and committed Kubernetes correlation are different evidence planes. No active-vs-dormant artifact/workload drilldown with digest confidence and actual counter coverage; a lack of pull series is not zero demand. | New child workstream: bounded source-qualified Usage exploration, joined to Runtime Usage |
| **Risk** | Critical findings, Critical+Running, Unsigned+Running, Unscanned+Running; links to Security/Runtime | Requires usable committed scan evidence, distinct artifact identity and correlated runtime confidence. Current four-card posture lacks per-artifact/workload exposure ranking and explicit unknown/signature support context; tag matches are weaker than digest. | #1465 security/evidence qualification plus a new Risk drilldown workstream using existing CVE Impact/Runtime |
| **Governance** | Retention/immutability coverage and explicitly Not Configured counts; link to Registry Governance | State must distinguish configured, not configured, not collected, unsupported, and unavailable. Replication/resilience is committed elsewhere but not represented as a focused analytical gap breakdown in this detail section; no fabricated percentages for unknown denominators. | #1465 provenance/state qualification and new Governance coverage/replication drilldown workstream |
| **Alerts & Anomalies** | Alertmanager primary, Metrics Source fallback; active/severity/suppressed indicators, source labels, filters and five-row records | Committed alerts and source errors exist; historical alert-rate/anomaly series is not established merely by active alert counts. Missing source, fallback, deduplication and partial errors must remain visible. This view already has richer filters than other Registry analytics views. | #952 existing Alert Source/worker analytics; narrow anomaly methodology only if authoritative historical evidence is available |
| **Insights** | Derived read-only candidate facts alongside central Intelligence active recommendation preview and link | Factual insights should report evidence freshness/confidence and stable asset/digest provenance, not imply a canonical Recommendation is automatically created. Current layout lacks a richer explanation/cross-domain evidence path for each candidate. | #1491 active-source/evidence scope; #899 central Intelligence handoff; no Registry-local recommendation lifecycle |

### Cross-domain presentation difference

The approved cross-domain shell, source selector, ready/snapshot cards, section loader, level-3 navigation, Violet tokens and responsive contract are already reused (#1097, #1099, #1122). The remaining difference is the **domain's analytical body**, not its global page chrome: Registry renders most sections inside one conditional partial with simple metric/card lists and limited evidence inspectors. Kubernetes Analytics has dedicated workload, utilization, storage, capacity, alerts and forecast paths; Object Storage separates Forecast, Capacity, Performance, Top Consumers, Alerts, and evidence-context partials. Avoid cloning their providers or manufacturing plots; reuse only shared information architecture, chart/table/empty-state primitives, and evidence interpretation where actual Registry data supports it.

## Delivery sequence and prioritization

| Order | Workstream | Priority rationale | Admission evidence |
| --- | --- | --- | --- |
| P0 | **Readiness and measured-history qualification** (#1108, #1464, #1465) | Validates whether an apparently sparse view reflects missing data, stale state, source retention or UI depth. Without this, charts and risk conclusions would mislead. | Real/fixture measured-range responses across 1h/24h/7d/30d, partial/unavailable cases, valid snapshot expiry, no worker-on-normal-GET |
| P1 | **Growth + Capacity analytical depth** (existing #1108, #1155/#1161) | Gives strongest direct comparison to current Kubernetes/Object Storage with real storage history/quota evidence. | Qualified series, denominator/forecast method, headroom, source lineage and no synthetic points |
| P1 | **Risk + Usage correlation drilldown** (new bounded children) | Main KAORI differentiation: cross-provider digest to Kubernetes workload/security, not a provider dashboard clone. | Distinct digest vs mutable tag, exact workload, scan capability, full evidence links, no duplicated severity counts |
| P2 | **Governance coverage + replication** (new bounded child) | Adds policy posture only when provider-native evidence is usable. | Configured/not configured/not collected/unsupported/unavailable tested separately, real replication gaps |
| P2 | **Alerts + Insights refinements** (existing #952, #1491, #899) | Mature basic Alert Records and central recommendation ownership already exist; improve provenance and contextual interpretation without new engines. | Explicit fallback/error/alert authority, immutable evidence/Rule Catalog links, no autonomous mutation |

**Issue hygiene:** Reuse existing open issues above. Create child implementation issues only for Usage, Risk, and Governance drilldowns not already covered by a narrow existing issue. No blanket rewrite of seven menus under the foundation #899. Record GitHub native parent/child and Project field metadata when supported; otherwise request manual GitHub Project updates.

## Domain-level Developer Check / Human Acceptance contract

Each implementation child must provide: (a) authoritative committed input and fixture matrix, including stale/partial/missing/provider-unsupported; (b) bounded query and no synchronous external fetch; (c) correct count semantics, separate source/identity/time-window qualifiers; (d) shared KAORI Hero/section/cards/tables/HTMX with default pagination five and responsive light/dark/keyboard states; (e) drilldown to the owning Inventory/Security/Runtime/Governance/Intelligence evidence; (f) existing Ruff, djLint, pytest, Pyright/Prettier/verify_* gates as relevant; (g) DevContainer Visual QA and signed Human Acceptance before promotion to official staging/main.

## Documentation reconciliation required

The existing Registry architecture Controls section contains older paragraphs claiming Registry Time Range only filters the age of the latest `current` snapshot and that measured history is pending #1108. Those paragraphs contradict the **present** `analytics.py` + `analytics_history.py` implementation and the same architecture's earlier “Measured Registry historical Analytics datasets (#1108)” section. Correct that outdated authority, keeping the separate warning that successful worker code does **not** prove real provider history availability or UAT admission.

## Provider-qualified Registry telemetry (#5125 work-branch candidate)

Registry is the KAORI domain, Harbor its first qualified provider. Generic `app/artifact_registry/analytics.py` and `analytics_history.py` must resolve each semantic metric key through `app/integrations/registry/metric_queries.py::qualified_registry_metric_query`, rather than importing Harbor PromQL directly. The resolver delegates Harbor to its existing registered `registry-harbor-v1` Metrics Source query profile; a provider without a separately qualified query profile returns an explicit unavailable metric dataset. This maintains provider-native inventory/security/governance/runtime evidence independently of metric query support.

The boundary does not assert that ECR/ACR/GAR or other Registry providers have equivalent telemetry or have been implemented. They require provider-specific capability/labels/identity/retention qualification and the existing Analytics full gates. MetricsSource/Prometheus/Thanos remain authoritative; worker-only queries, source scoping, recorded errors and the current bounded history budget are preserved. This change is not a new query framework, registry engine or provider-clone UI, and it is not the independent internal Artifact Storage S3 workstream #570. This is a draft candidate until exact-head Developer Check, Full Admission and human staging/UAT.

### Local review reconciliation: committed Usage, Risk and Governance (#4617–#4619)

Consolidate the overlapping held candidates #4625, #4626 and #4627 without
reverting the current alert source, measured growth, capacity or evidence
workspace. Usage counts only current ready provider observations with
finite nonnegative metrics and identified positive pull counters. Risk
artifact coverage is bounded to the committed artifact estate. Retention
and immutability use explicitly classified policy observations, not the
inventory project total; inconsistent or unavailable governance evidence
remains unknown rather than fabricated zero or capped 100 percent. The
Governance panel renders unknown values as N/A, including missing assessed
counts. No new provider requests, release authority or policy mutation.
Local regression, actual committed snapshot and human Visual UAT remain
required; formal CI and Developer Check are held.
