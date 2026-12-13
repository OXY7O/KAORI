# Outbound Security Governance

Authority: owner-approved #6361; security baseline #638/#4017; external trust
#5944/#5948; lifecycle and provider ownership contracts. Implementation child
#6362 establishes declaration metadata only. Source baseline:
`kaori/review/staging-uat@942a82107ec0bb10b35857d25d67a49ce9c4d6aa`.

## Mandatory contract

Every available provider declares its destination admission mechanism(s) in
the existing provider matrix. Planned providers declare `not_admitted` and
must not acquire registration or runtime authority through metadata.
The declaration is an architecture requirement, not an approval, verified
control, or runtime entitlement. No default allow-all mode.

| Mode | Authority and requirements |
| --- | --- |
| configurable_origin | Explicit administrative exact destination decision, independently admitted network egress/DNS, scoped provider and revision. |
| fixed_origin | Source-controlled exact destination and protocol, verified TLS, no arbitrary endpoint override. |
| managed_infrastructure | Independently admitted cluster/asset endpoint and immutable identity; retain native API authentication and authorization. |
| deployment_owned | Installer-owned identity and bootstrap trust, separate from external registration; no circular dependency on the application database. |
| git_source | Governed repository/ref/commit and transport destination; independent scoped credential and source qualification. |
| execution_target | Committed host/inventory identity, host key/SSH trust, target scope and independent execution approval. |
| not_admitted | Planned capability; no registration or outbound permission. |

For multi-mode providers, each destination must satisfy its applicable
authority. A valid Git source never approves an SSH target. External OpenBao
approval never authorizes internal bootstrap, or vice versa. Do not interpret
multiple modes as alternative bypasses.

## Source baseline and coverage gaps

| Provider | Required target mode | Observed source control | Remaining qualification |
| --- | --- | --- | --- |
| Harbor | configurable_origin | `registry/providers/harbor/transport_policy.py` calls committed origin revision | Audit all paths, proof/revocation and runtime parity #6363 |
| Vault | configurable_origin | `secrets_management/secrets_pki/providers/kv2_transport.py` exact HTTPS and committed origin | All consumers, stale proof and worker parity #6363 |
| OpenBao | configurable_origin / deployment_owned | External KV transport; separate internal bootstrap | Prove separation and both lifecycle paths #6363 |
| Prometheus / Thanos | configurable_origin | Shared `metrics_source/adapters/prometheus_http/client.py` configurable endpoint/TLS | Enumerate all query/probe/worker paths; admission enforcement #6364 |
| Alertmanager | configurable_origin | `alert_source/providers/alertmanager/client.py` endpoint/TLS | All read/control/binding paths #6364 |
| MinIO | configurable_origin | `object_storage/providers/minio/transport.py` custom CA qualification | All S3/admin/consumer paths and independent storage boundary #6365 |
| Kubernetes | managed_infrastructure | `container_orchestrator/adapters/kubernetes_api/client.py` client TLS | Exact cluster identity, endpoint, lifecycle and all SDK callers #6366 |
| Ansible | git_source / execution_target | Existing source qualification and reviewed inventory/plan architecture #556/#4796/#5172 | Git subprocess destinations, host identity and execution gates #6366 |
| GitHub | fixed_origin | `source_control/source_control/providers/github/transport.py` fixed api.github.com, verified TLS, redirects and ambient proxy disabled | Audit all API calls, credential scope and future GHES boundary #6367 |

Paths above are relative to `app/integrations/`. This is a bounded source
inventory of principal transport owners, not a complete call-graph audit,
deployed control census or runtime test result. All ten available provider
kinds are classified; each planned provider is explicitly non-admitted.

## Threat and verification contract

| Threat / boundary | Required mitigation | Verification |
| --- | --- | --- |
| Unauthorized destination or credential disclosure | Validate exact scoped origin/target before any credential-bearing request | Unapproved/wrong-provider/wrong-port cases produce no network I/O |
| DNS rebinding, proxy/redirect escape | Independent network admission; validate effective destination and restrict redirect/proxy behavior | Controlled DNS and redirect/proxy negative tests; network policy evidence |
| TLS impersonation | Verify hostname and certificate chain with scoped System/Custom CA, or protocol-specific trust | Wrong CA, hostname, host key and rotation tests |
| Stale approval / proof | Bind committed decision revision and exact configuration to proof; recheck at use; revoke safely | Revision race, revoked target, stale proof and queued-job replay tests |
| Cross-domain privilege escalation | Separate origin, credentials, provider RBAC, consumer eligibility and execution approval | Cross-provider/instance and insufficient-role negative cases |
| Bootstrap lockout | Preserve installer-owned trust and independent recovery | Fresh install/restart and rollback evidence; no automatic authority migration |
| Audit leakage | Record sanitized decision, actor, revision and evidence reference; no secrets | Audit integrity, redaction and failed-transaction tests |

Do not treat origin approval as firewall configuration or DNS enforcement.
External systems and network owners remain authoritative. Use the existing
committed decision service, independent network control, TLS custody and
provider adapter contracts. Enforce at registration/draft probe, configuration
change, validation, runtime, bindings, inventory, scheduled jobs, worker
execution and downstream consumers. Fail closed where admission is required.
No silent approval of historical endpoints, automatic widening, ENV fallback,
or lowering of native protections. Rollout and existing-instance adoption need
explicit provider-specific evidence, safe rollback and Human Acceptance.

## Administrative and operational ownership

Settings will own administrative Integration Security through the existing
navigation taxonomy and shared components (#6368). Move Origin Approvals out
of Integration Overview only when the alternative path and existing dual RBAC
are preserved. Provider workspaces show contextual admission status and links;
normal operational UI reads committed state. No duplicate policy registry.

Notification delivery, identity providers (LDAP/OIDC), independent
Report/Archive storage, callbacks and installer bootstrap are adjacent outbound
surfaces, not interchangeable Integration provider kinds. Audit their existing
authority and coordinate #1429/#5947/#5822 and relevant bootstrap issues under
#6369. No implied changes to those systems.

## Delivery sequence

#6362 classification and source baseline; #6363 existing decision enforcement;
#6364 Observability; #6365 Storage; #6366 Orchestration; #6367 Source Control;
#6368 Settings and contextual UI; #6369 security assurance and admission.
Catalog validation is not proof of runtime protection. No runtime enforcement
change or production migration is part of #6362. Each later workstream needs
exact source path inventory, existing gate checks, positive/negative tests,
worker parity and controlled UAT before official admission. Keep #6361 open
until all accepted. Existing controls remain mandatory throughout.
