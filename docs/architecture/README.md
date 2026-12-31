# KAORI architecture references

Use these documents as stable development context before changing cross-domain behavior.

Read the references in this order:

1. `../product/README.md`: canonical KAORI platform direction, capability boundaries, maturity labels, page-review contract, and wording rules.
2. `module-structure.md`: default package, dependency, service, and README rules.
3. `integration-lifecycle.md`: mandatory lifecycle followed by every external integration.
4. `integration-runtime.md`: shared runtime, health, diagnostics, snapshot, and refresh architecture.
5. `provider-adapter.md`: provider adapter responsibilities and testing contract.
6. `capability-framework.md`: canonical capability discovery and feature-readiness rules.
7. `compatibility-framework.md`: version/profile mapping and limitation rules.
8. `consumer-pattern.md`: asset-consumer boundary and simplified primary/secondary/fallback flow.
9. `artifact-registry-domain.md`: provider-neutral Artifact Registry ownership, scalable sync topology, alert analytics, and large-estate collection rules.
10. `artifact-registry-alert-analytics-contract.md`: Registry Alert Source reuse, materialized alert evidence, and fast Analytics delivery boundary.
11. `analytics-materialization-extension-standard.md`: reusable cross-domain Analytics source, dataset, collector/worker, committed snapshot, and loading contract for future integrations.
12. `notification-delivery-lifecycle-safety.md`: notification source-ledger dedup identity, archive/aggregate parity, safe compaction gates and failure-injection UAT.
13. `audit-event-producer-security-retention-matrix.md`: partial verified AuditEvent writer inventory, privacy/permission boundaries, unapproved retention decisions and fail-closed export/cleanup conditions.
14. `source-control-github-app-foundation.md`: GitHub.com App multi-organization identity, installation grants, security, committed evidence, and future GHES boundary (#559/#958).

15. `outbound-security-governance.md`: mandatory provider destination admission classification, independent transport/trust boundaries, and staged enforcement evidence (#6361).

Domain-specific rules live beside complex code in `app/<domain>/README.md`. General architecture rules belong here, while product direction belongs in `docs/product`, to avoid duplicated and drifting documentation.

## Quality and Refactor Governance

- [Quality and Architecture Gates](quality-gates.md)
- [CDEvents Delivery Lineage Architecture](cdevents-delivery-lineage.md) — pinned delivery-observability identity, vocabulary, trust, retry, and failure contract
- [Operational Data Semantics](../superpowers/specs/2026-08-25-kaori-operational-data-semantics-design.md) — canonical Inventory/Dashboard/Analytics/Intelligence/Alert Intelligence authority boundaries
- [Release Surface Coverage](RELEASE_SURFACE_COVERAGE.md)
- [Controlled Refactor Roadmap](refactor-roadmap.md)
- [`architecture-debt-baseline.json`](architecture-debt-baseline.json) — machine-readable temporary debt ledger

