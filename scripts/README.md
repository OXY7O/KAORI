# KAORI Application Scripts

The top-level `scripts/` directory is reserved for KAORI application lifecycle, application validation, database/bootstrap, frontend build support, and application release verification.

Use other ownership boundaries for non-application tooling:

- `example/` — standalone demo/integration bootstrap stacks and disposable helpers.
- `deploy/` — staging/production Host deployment tooling.
- `.github/` — GitHub Actions workflow and runner/CI orchestration authority.

Do not add provider demo bootstrap, disposable runner bootstrap, private Host administration, or environment-specific operational scripts under `scripts/`.

Scripts that validate KAORI source/runtime contracts remain application-owned when they are part of the product release/admission boundary. Their operator output should follow [`docs/engineering/TERMINAL_OUTPUT.md`](../docs/engineering/TERMINAL_OUTPUT.md).


## Product and engineering boundary — approved direction (#5944, #5963)

A supported product installation uses one installation/lifecycle engine, canonical ENV contract, secure defaults and release artifacts. Contributor DevContainer, hosted UAT, KAORI-owned edge and internal deployment automation are separate engineering concerns. The inventory below is an exact tracked-file baseline, not evidence that all scripts are active or that a new layout has been implemented.

### Consolidation rules

- Fresh-only review applies to scripts and application helpers: remove superseded transition-only functions, wrappers, flags and fixtures when their supported caller chain is absent. A test of obsolete behavior alone does not establish a product dependency. Prefer deleting rather than moving dead code; do not introduce a new cleanup framework.
- Retain one owner for each script; group by operational responsibility and keep product-only dependencies in the release distribution.
- Prefer existing `deploy/`, `example/`, `.github/` and DevContainer boundaries. Separate shared installer logic from contributor adapters and internal deployment; do not duplicate engines.
- Trace direct and transitive invocation from CLI, Compose, Dockerfile, Python imports, package commands, workflows, tests, docs, and release allowlists before each move or deletion.
- Existing `quality_gate.sh`, `developer_check_plan.py`, and `release_surface_registry.py` are active reference authorities. The planner currently matches `scripts/verify_` paths; relocation must preserve full gate selection and release surface coverage.
- Preserve schema migration, new-format backup/restore, recovery custody, and native lifecycle. Retire superseded pre-release migration/compatibility paths in coordination with #5961 and #5624, not genuine product recovery.
- Update path resolution, imports, manifests, tests and docs atomically with each relocation. No permanent compatibility wrappers merely to keep obsolete paths alive.
- Do not interpret the absence of a reference in a partial scan as evidence that a script is unused. Historical documentation references alone do not establish a supported runtime consumer.
- Verify existing checks and actual packaging before integration; official admission remains HOLD.

### Observed dependency examples

| Existing consumer | Observed dependency |
| --- | --- |
| `kaori` | `scripts/setup/environment.sh`, DevContainer lifecycle, configuration and migration helpers |
| `scripts/quality_gate.sh` | CI test summaries and numerous root `verify_*` checks |
| `scripts/developer_check_plan.py` | Exact script paths and the `scripts/verify_` prefix |
| `scripts/release_surface_registry.py` | Exact verifier paths for release-visible surfaces |
| `Dockerfile` | Frontend scripts, runtime database/server helpers and selected operator modules |
| `scripts/build_runtime_archive.sh` | Runtime allowlist including database wait and production ENV validation |
| `scripts/build_source_archive.sh` | Source hygiene verifier |

## Baseline script inventory

Tracked blob inventory at `b3413f40867e5d1e28f3000d72629e75bf21576a`: **151 files**, including 132 at the root, 18 under `devcontainer/` and one under `setup/`. Functional groupings are preliminary ownership classifications. Exact per-file caller tracing, final destination and retire decisions are pending; no deletion or relocation is represented by this baseline.

### Product runtime and server reconciliation (6)

Retain required runtime operations; reconcile server-specific implementation with the universal product engine before relocation.

- `init_db.sh`
- `server_database_boundary.py`
- `server_migrate_db.sh`
- `server_native_migrate.py`
- `validate_production_env.py`
- `wait_for_db.py`

### Setup and contributor lifecycle (19)

Split shared product engine from contributor-only bootstrap, source upgrades and qualification fixtures after caller tracing.

- `devcontainer/auto-bootstrap-db.sh`
- `devcontainer/bootstrap-db.sh`
- `devcontainer/cli-presentation.sh`
- `devcontainer/committed_storage_fixture.py`
- `devcontainer/configuration.sh`
- `devcontainer/fresh-common.sh`
- `devcontainer/fresh-compose.sh`
- `devcontainer/fresh-install.sh`
- `devcontainer/grant_postgres_runtime.sql`
- `devcontainer/lifecycle.sh`
- `devcontainer/migrate.py`
- `devcontainer/provision_native_startup.py`
- `devcontainer/provision_postgres_runtime_role.sql`
- `devcontainer/qualify_native_proxy.py`
- `devcontainer/qualify_report_database_storage.py`
- `devcontainer/qualify_runtime_workload_native.py`
- `devcontainer/report_database_fixture.py`
- `devcontainer/report_database_fixture_worker.py`
- `setup/environment.sh`

### Frontend build and verification (6)

Retain build and verification consumers; group without breaking the locked frontend pipeline.

- `bootstrap_frontend_assets.sh`
- `build_css.mjs`
- `test_offline_frontend.sh`
- `vendor_frontend_assets.mjs`
- `verify_css_build.mjs`
- `verify_frontend_assets.mjs`

### CI and release engineering (17)

Keep engineering authority outside the customer bundle; trace direct and transitive calls before moving.

- `audit_branch_rulesets.sh`
- `build_runtime_archive.sh`
- `build_source_archive.sh`
- `ci_admission.py`
- `ci_admission_policy.py`
- `ci_delivery_context.py`
- `ci_delivery_notify.py`
- `ci_zap_safe_summary.py`
- `developer_check_plan.py`
- `environment-credential-preflight.sh`
- `finalize_changelog.py`
- `publication_actions_inventory.py`
- `publication_history_coverage.py`
- `publication_inventory.py`
- `publication_release_assets_inventory.py`
- `publication_release_inventory.py`
- `publication_workflow_runs_inventory.py`

### Quality and contract verification (98)

Retain active checks; group by existing engineering and domain ownership, not by language; preserve gate coverage and selector semantics.

- `quality_gate.sh`
- `release_surface_registry.py`
- `verify_access_final_lock.py`
- `verify_access_ownership.py`
- `verify_activity_audit_final_lock.py`
- `verify_alertmanager_consumer_profiles.py`
- `verify_analytics_compact_label_standard.py`
- `verify_analytics_final_lock.py`
- `verify_analytics_pdf_publication.py`
- `verify_application_package_architecture.py`
- `verify_application_shell_standard.py`
- `verify_architecture_boundaries.py`
- `verify_authentication_surface_final_lock.py`
- `verify_automation_control.py`
- `verify_celery_topology.py`
- `verify_code_health.py`
- `verify_code_health_baseline_integrity.py`
- `verify_configmap_management_standard.py`
- `verify_configuration_inventory_standard.py`
- `verify_core_kubernetes_final_lock.py`
- `verify_core_workspace_code_health.py`
- `verify_core_workspace_legacy_cleanup.py`
- `verify_core_workspace_ui_lock.py`
- `verify_dark_mode_standard.py`
- `verify_data_lifecycle_final_lock.py`
- `verify_definition_registry.py`
- `verify_domain_namespace_architecture.py`
- `verify_engineering_standard.py`
- `verify_environment_contract.py`
- `verify_feature_test_coverage.py`
- `verify_filter_layout_standard.py`
- `verify_final_release.py`
- `verify_governance_final_lock.py`
- `verify_hero_component_standard.py`
- `verify_identity_provider_architecture.py`
- `verify_import_cycles.py`
- `verify_ingress_inventory_standard.py`
- `verify_integration_domain_navigation.py`
- `verify_integration_provider_foundation.py`
- `verify_integrations_final_lock.py`
- `verify_integrations_title_case.py`
- `verify_intelligence_baseline_lock.py`
- `verify_internal_import_symbols.py`
- `verify_inventory_final_lock.py`
- `verify_javascript_syntax.py`
- `verify_job_progress_final_lock.py`
- `verify_kubernetes_operations_final_lock.py`
- `verify_metrics_source_consumer_profiles.py`
- `verify_migration_graph.py`
- `verify_minio_object_storage_provider.py`
- `verify_module_reachability.py`
- `verify_namespace_inventory_standard.py`
- `verify_node_inventory_standard.py`
- `verify_notification_activity_center.py`
- `verify_notification_center_final_lock.py`
- `verify_notification_channels.py`
- `verify_notification_surface_style.py`
- `verify_object_storage_analytics.py`
- `verify_object_storage_inventory_final_lock.py`
- `verify_obsolete_files.py`
- `verify_operational_dashboard_standard.py`
- `verify_operational_data_semantics.py`
- `verify_operational_delivery_policy.py`
- `verify_operational_feedback_coverage.py`
- `verify_platform_operations_final_lock.py`
- `verify_pod_inventory_standard.py`
- `verify_pre_release_lint_cleanup.py`
- `verify_pre_release_type_safety.py`
- `verify_provider_frontpage_consistency.py`
- `verify_python_lock_reproducibility.py`
- `verify_python_syntax.py`
- `verify_release_governance.py`
- `verify_release_surface_coverage.py`
- `verify_report_generation_contract.py`
- `verify_report_job_standard.py`
- `verify_report_runtime_imports.py`
- `verify_report_storage_resilience.py`
- `verify_reports_worker_runtime.py`
- `verify_secret_management_standard.py`
- `verify_service_inventory_standard.py`
- `verify_settings_final_lock.py`
- `verify_sidebar_navigation_standard.py`
- `verify_single_pdf_engine.py`
- `verify_snapshot_context_bar_standard.py`
- `verify_source_hygiene.sh`
- `verify_storage_inventory_standard.py`
- `verify_tabular_export_standard.py`
- `verify_template_dependencies.py`
- `verify_test_domain_architecture.py`
- `verify_test_prerequisites.py`
- `verify_test_source_paths.py`
- `verify_test_taxonomy.py`
- `verify_title_case_standard.py`
- `verify_tls_certificate_governance_standard.py`
- `verify_ui_reuse.py`
- `verify_ui_style.py`
- `verify_welcome_final_lock.py`
- `verify_workload_inventory_standard.py`

### Report publication (2)

Trace runtime and migration consumers before deciding retain, move or retire.

- `report_native_publication.py`
- `report_publication_handoff_writer.py`

### Historical namespace cleanup (2 retired)

The baseline contained two one-time migration helpers. Both are removed in
the fresh-only workstream; they are not product recovery or schema migration.

| Retired path | Consumer and disposition evidence |
| --- | --- |
| `cleanup_retired_application_namespaces.py` | All 22 forbidden application roots contain zero tracked blobs at `f31793ade8dc4f03aac82ddb3e1a895d1744f539`. The existing application package architecture verifier remains authoritative. |
| `cleanup_retired_test_namespaces.py` | All 44 historical test prefixes contain zero tracked blobs; all 44 canonical replacement prefixes contain tracked files. The existing test domain architecture verifier remains authoritative. |

Reviewed exact-ref workflow definitions, quality gate, Developer Check planner,
release surface registry, archive builders, Dockerfile, Compose, DevContainer
hooks, CI runner scripts, primary development/testing documentation, relevant
architecture contracts and namespace verifiers. No invocation was found in
these inspected consumers. The helpers are not required by fresh installations.
A repository-wide symbol/consumer audit and existing executable gates remain
required before final acceptance. Historical source is retained in Git, not
through compatibility wrappers or a replacement cleanup script.

Current tracked script count after this tranche: **149**, including 130 root
files, 18 DevContainer files and one setup file (historical baseline: 151).

### Index (1)

Retain as the canonical script index.

- `README.md`

## Existing DevContainer PostgreSQL schema upgrade (operator only)

**Do not run** `flask db upgrade` using the runtime Flask `DATABASE_URL`.
Only the one-shot `db-bootstrap` Compose service can use the dedicated
`kaori_migrator` credential, then refresh grants for `kaori_runtime`.
The guarded, explicit **existing DB** upgrade command from the repository root:

```sh
python scripts/verify_migration_graph.py
docker compose -f compose.yml -f .devcontainer/compose.devcontainer.yml \
  run --rm db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only
```

**Important:** `run --rm db-bootstrap --upgrade-only` is incorrect:
Compose replaces the service command with the bare flag, so the image
entrypoint executes `--upgrade-only` as a program and fails before Alembic.
Providing the full script command is required for an existing database.
DevContainer `db-first-run` is virgin-schema only; it will not auto-upgrade
an existing or partially migrated database.

The guarded script validates APP_ENV, separate migration credential and
non-superuser database ownership, calls `scripts/init_db.sh --schema-only`,
refreshes runtime role grants and seeds RBAC without creating a fresh admin
for `--upgrade-only`. Never use `flask db stamp`, edit `alembic_version`,
drop tables or reset the PostgreSQL volume to bypass a migration error.
From the running DevContainer terminal use
`flask --app run:app db current` and inspect the new head after
successful upgrade. If a different environment already applied a renamed
review-only revision, stop and reconcile migration evidence first; this
correction assumes the reported DevContainer is at
`20261013_limit_exposure`.
